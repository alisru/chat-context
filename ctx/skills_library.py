"""
Central Cross-AI Skills Library for Chat Context MCP.

Maintains `<ROOT>/skills/<slug>/SKILL.md` as the single unified on-disk library
by automatically harvesting and copying skills from:
  1. Local coding agent folders (~/.claude/skills, ~/.gemini/antigravity/skills, ~/.cursor/skills)
  2. Bundled `mcp_skill_pack/skills/`
  3. Archived Gemini/Claude/ChatGPT canvases with YAML frontmatter
  4. Scraped Gemini inline Skill Cards (`id LIKE 'skill-card-%'` or `type = 'skill'`)
  5. Archived assistant chat turns containing fenced SKILL.md blocks

Every discovered skill is materialized as a real `<ROOT>/skills/<slug>/SKILL.md`
copy on server startup and on every chat ingest — never left stranded in RAM or
scattered across separate folders.
"""
from __future__ import annotations

import logging
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_log = logging.getLogger(__name__)


def _row_val(row: Any, key: str, idx: int) -> Any:
    if isinstance(row, sqlite3.Row) or isinstance(row, dict):
        return row[key]
    return row[idx]

from . import db as _db
from .db import DATA_ROOT, ROOT
from .storage_codec import decompress_text

SKILLS_DIR = DATA_ROOT / "skills"
BUNDLED_MCP_SKILLS_DIR = ROOT / "mcp_skill_pack" / "skills"
MAX_RESOURCE_BYTES = 65_536
TEXT_EXTS = {
    ".md", ".txt", ".py", ".js", ".ts", ".json", ".yaml", ".yml",
    ".toml", ".sh", ".ps1", ".bat", ".css", ".html", ".sql", ".csv",
}

DEFAULT_AGENT_DIRS: Dict[str, Path] = {
    "claude": Path.home() / ".claude" / "skills",
    "antigravity": Path.home() / ".gemini" / "antigravity" / "skills",
    "cursor": Path.home() / ".cursor" / "skills",
}

_PLACEHOLDER_SKILL_NAMES = {
    "my-skill", "example-skill", "skill-name", "your-skill", "sample-skill",
    "new-skill", "test-skill", "template", "name", "slug",
}

_GENERIC_CARD_TITLE_RE = re.compile(r"^skill\s*card\s*\d+$", re.IGNORECASE)

_FRONTMATTER_START_RE = re.compile(
    r"^\s*---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)(.*)",
    re.DOTALL,
)
_FENCED_SKILL_RE = re.compile(
    r"```(?:markdown|md|yaml|yml|text|skill)?\s*\r?\n(\s*---\s*\r?\n.*?\r?\n---\s*\r?\n.*?)```",
    re.DOTALL | re.IGNORECASE,
)

_COPYTREE_IGNORE = shutil.ignore_patterns(".*", "__pycache__", "node_modules")


def _safe_slug(name: str) -> str:
    s = (name or "").strip().lower()
    s = re.sub(r"^(user:|plugin:|system:|skill\s*:\s*|skill\s+card\s*:\s*)", "", s)
    s = re.sub(r"[^a-z0-9._-]+", "-", s).strip("-.")
    if not s or ".." in s or "/" in s or "\\" in s:
        raise ValueError(f"Invalid skill name: {name!r}")
    return s


def _yaml_quote(text: str) -> str:
    clean = re.sub(r"\s+", " ", (text or "")).strip().replace("\\", "\\\\").replace('"', '\\"')
    return f'"{clean}"'


def _extract_yaml_field(block: str, field: str) -> str:
    """Extract a scalar or multi-line (| / > / indented) YAML field from frontmatter."""
    lines = block.splitlines()
    key_re = re.compile(rf"^(\s*){re.escape(field)}\s*:\s*(.*)$")
    for idx, line in enumerate(lines):
        m = key_re.match(line)
        if not m:
            continue
        base_indent = len(m.group(1))
        val = m.group(2).strip()
        if val in ("|", "|-", "|+", ">", ">-", ">+"):
            collected: List[str] = []
            for cont in lines[idx + 1:]:
                if not cont.strip():
                    if collected:
                        collected.append("")
                    continue
                indent = len(cont) - len(cont.lstrip(" \t"))
                if indent <= base_indent:
                    break
                collected.append(cont.strip())
            return re.sub(r"\s+", " ", " ".join(collected)).strip()
        if not val:
            collected = []
            for cont in lines[idx + 1:]:
                if not cont.strip():
                    break
                indent = len(cont) - len(cont.lstrip(" \t"))
                if indent <= base_indent:
                    break
                collected.append(cont.strip())
            return re.sub(r"\s+", " ", " ".join(collected)).strip()
        # Strip matching surrounding quotes
        if (len(val) >= 2) and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
            val = val[1:-1]
        return val.strip()
    return ""


def _parse_frontmatter(text: str, fallback_name: str) -> Tuple[str, str]:
    """Extracts (name, description) from YAML frontmatter without external deps."""
    name = fallback_name
    desc = ""
    m = re.match(r"^\s*---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)", text, re.DOTALL)
    if m:
        block = m.group(1)
        parsed_name = _extract_yaml_field(block, "name")
        parsed_desc = _extract_yaml_field(block, "description")
        if parsed_name:
            name = parsed_name
        if parsed_desc:
            desc = parsed_desc
    if not desc:
        body = re.sub(r"^\s*---\s*\r?\n.*?\r?\n---\s*", "", text, count=1, flags=re.DOTALL)
        for line in body.splitlines():
            clean = line.strip().lstrip("#").strip()
            if clean:
                desc = clean[:220]
                break
    return name, desc


def _extract_skill_blocks(text: str, require_fence: bool = False, allow_placeholder: bool = False) -> List[Tuple[str, str, str]]:
    """
    Extracts validated (name, description, full_skill_md) tuples from raw text.
    Requires strict YAML frontmatter with both `name:` and `description:` plus >= 40 chars of body.
    """
    if not text or "---" not in text or "name:" not in text.lower() or "description:" not in text.lower():
        return []

    candidates: List[str] = []
    if not require_fence and text.lstrip().startswith("---"):
        candidates.append(text.strip())
    for m in _FENCED_SKILL_RE.finditer(text):
        candidates.append(m.group(1).strip())

    found: List[Tuple[str, str, str]] = []
    seen_local: set[str] = set()
    for cand in candidates:
        fm = _FRONTMATTER_START_RE.match(cand)
        if not fm:
            continue
        block, body = fm.group(1), fm.group(2).strip()
        if len(body) < 40:
            continue
        raw_name = _extract_yaml_field(block, "name")
        desc = _extract_yaml_field(block, "description")
        if not raw_name or not desc:
            continue
        if len(raw_name) > 80 or len(desc) < 12:
            continue
        if "<" in raw_name or ">" in raw_name or "{" in raw_name:
            continue
        try:
            slug = _safe_slug(raw_name)
        except ValueError:
            continue
        if len(slug) < 2 or (not allow_placeholder and slug in _PLACEHOLDER_SKILL_NAMES) or slug in seen_local:
            continue
        seen_local.add(slug)
        found.append((raw_name, desc[:260], cand))
    return found


def _skill_md_from_card(title: str, content: str, allow_placeholder: bool = False) -> Optional[Tuple[str, str, str, str]]:
    """
    Converts a scraped Gemini inline Skill Card (id='skill-card-*' or type='skill')
    into a validated (slug, name, description, full_skill_md) tuple.
    """
    body = (content or "").strip()
    if len(body) < 40:
        return None

    # If the card already carries valid YAML frontmatter, prefer it verbatim
    direct = _extract_skill_blocks(body, require_fence=False, allow_placeholder=allow_placeholder)
    if direct:
        raw_name, desc, full_md = direct[0]
        return (_safe_slug(raw_name), raw_name, desc, full_md)

    raw_title = (title or "").strip()
    if not raw_title or _GENERIC_CARD_TITLE_RE.match(raw_title):
        # Try to recover a title from the first markdown heading
        hm = re.search(r"^\s*#{1,3}\s+(.+?)\s*$", body, re.MULTILINE)
        if hm:
            raw_title = hm.group(1).strip()
        else:
            return None

    raw_title = re.sub(r"^(?:user:|plugin:|system:)\s*", "", raw_title, flags=re.IGNORECASE).strip()
    if not raw_title or len(raw_title) > 100 or "<" in raw_title or "{" in raw_title:
        return None

    try:
        slug = _safe_slug(raw_title)
    except ValueError:
        return None
    if len(slug) < 2 or (not allow_placeholder and slug in _PLACEHOLDER_SKILL_NAMES):
        return None

    desc = ""
    for line in body.splitlines():
        clean = line.strip()
        if not clean or clean.startswith("#") or clean.startswith("```") or clean == "---":
            continue
        clean = re.sub(r"^[-*•]\s+", "", clean).strip()
        if len(clean) >= 12:
            desc = clean[:240]
            break
    if not desc:
        desc = f"Scraped skill: {raw_title}"

    full_md = f"---\nname: {slug}\ndescription: {_yaml_quote(desc)}\n---\n\n{body}\n"
    return (slug, slug, desc, full_md)


def _scan_archive_db(db_path: Optional[Path] = None, max_canvases: int = 250, max_messages: int = 120) -> List[Dict[str, Any]]:
    """
    Mines SKILL.md definitions from archived canvases, scraped Gemini Skill Cards,
    and assistant messages via SQLite FTS5. Fast and compression-safe.
    """
    target_db = Path(db_path) if db_path is not None else _db.DB_PATH
    if not target_db.exists() or not target_db.is_file():
        return []

    seen: Dict[str, Dict[str, Any]] = {}
    con: Optional[sqlite3.Connection] = None
    try:
        con = _db.connect(target_db)
    except Exception as exc:
        _log.warning("skills_library: failed to open archive DB %s: %s", target_db, exc)
        return []

    try:
        # 1. Archived canvases with YAML frontmatter via canvases_fts
        try:
            cv_rows = con.execute(
                """
                SELECT cv.id, cv.chat_id, cv.title, cv.content, cv.updated, c.title AS chat_title, c.source
                FROM canvases_fts f
                JOIN canvases cv ON cv.rowid = f.rowid
                LEFT JOIN chats c ON cv.chat_id = c.id
                WHERE canvases_fts MATCH 'name AND description'
                ORDER BY cv.updated DESC
                LIMIT ?
                """,
                (max_canvases,),
            ).fetchall()
            for r in cv_rows:
                raw_content = _row_val(r, "content", 3)
                content = decompress_text(raw_content) if raw_content is not None else ""
                if not content:
                    continue
                r_id = _row_val(r, "id", 0)
                r_chat_id = _row_val(r, "chat_id", 1)
                r_title = _row_val(r, "title", 2)
                r_updated = _row_val(r, "updated", 4)
                r_chat_title = _row_val(r, "chat_title", 5)
                r_source = _row_val(r, "source", 6)
                for raw_name, desc, skill_md in _extract_skill_blocks(content, require_fence=False):
                    slug = _safe_slug(raw_name)
                    key = slug.lower()
                    if key in seen:
                        continue
                    seen[key] = {
                        "slug": slug,
                        "name": raw_name,
                        "description": desc,
                        "source": "archive:canvas",
                        "path": f"archive:canvas:{r_id}",
                        "uri": f"skill://{slug}",
                        "chat_id": str(r_chat_id or ""),
                        "canvas_id": str(r_id or ""),
                        "chat_title": str(r_chat_title or r_title or ""),
                        "platform": str(r_source or ""),
                        "updated": str(r_updated or ""),
                        "has_resources": False,
                        "resource_files": [],
                        "bytes": len(skill_md.encode("utf-8")),
                        "_content": skill_md,
                    }
        except sqlite3.OperationalError as exc:
            _log.debug("skills_library: canvases_fts scan skipped: %s", exc)
        except Exception as exc:
            _log.warning("skills_library: canvases_fts scan failed: %s", exc)

        # 2. Scraped Gemini inline Skill Cards (id LIKE 'skill-card-%' or type = 'skill')
        try:
            card_rows = con.execute(
                """
                SELECT cv.id, cv.chat_id, cv.title, cv.type, cv.content, cv.updated, c.title AS chat_title, c.source
                FROM canvases cv
                LEFT JOIN chats c ON cv.chat_id = c.id
                WHERE cv.id LIKE 'skill-card-%'
                   OR cv.id LIKE 'claude-skill-%'
                   OR cv.id LIKE 'chatgpt-skill-%'
                   OR LOWER(COALESCE(cv.type, '')) = 'skill'
                ORDER BY cv.updated DESC
                LIMIT ?
                """,
                (max_canvases,),
            ).fetchall()
            for r in card_rows:
                raw_content = _row_val(r, "content", 4)
                content = decompress_text(raw_content) if raw_content is not None else ""
                if not content:
                    continue
                r_id = _row_val(r, "id", 0)
                r_chat_id = _row_val(r, "chat_id", 1)
                r_title = _row_val(r, "title", 2)
                r_updated = _row_val(r, "updated", 5)
                r_chat_title = _row_val(r, "chat_title", 6)
                r_source = _row_val(r, "source", 7)
                parsed = _skill_md_from_card(str(r_title or ""), content)
                if not parsed:
                    continue
                slug, raw_name, desc, skill_md = parsed
                key = slug.lower()
                if key in seen:
                    continue
                seen[key] = {
                    "slug": slug,
                    "name": raw_name,
                    "description": desc,
                    "source": "archive:skill_card",
                    "path": f"archive:skill_card:{r_id}",
                    "uri": f"skill://{slug}",
                    "chat_id": str(r_chat_id or ""),
                    "canvas_id": str(r_id or ""),
                    "chat_title": str(r_chat_title or r_title or ""),
                    "platform": str(r_source or ""),
                    "updated": str(r_updated or ""),
                    "has_resources": False,
                    "resource_files": [],
                    "bytes": len(skill_md.encode("utf-8")),
                    "_content": skill_md,
                }
        except sqlite3.OperationalError as exc:
            _log.debug("skills_library: skill card scan skipped: %s", exc)
        except Exception as exc:
            _log.warning("skills_library: skill card scan failed: %s", exc)

        # 3. Archived assistant chat turns with fenced SKILL.md blocks via chunks_fts
        try:
            chat_hits = con.execute(
                """
                SELECT DISTINCT ch.chat_id
                FROM chunks_fts f
                JOIN chunks ch ON ch.id = f.rowid
                LEFT JOIN chats c ON ch.chat_id = c.id
                WHERE chunks_fts MATCH 'skill* AND name AND description'
                ORDER BY c.updated DESC
                LIMIT ?
                """,
                (min(max_messages, 80),),
            ).fetchall()
            cand_cids = [str(_row_val(r, "chat_id", 0)) for r in chat_hits if _row_val(r, "chat_id", 0)]
            msg_rows = []
            if cand_cids:
                ph = ",".join("?" for _ in cand_cids)
                msg_rows = con.execute(
                    f"""
                    SELECT m.idx, m.chat_id, m.text, c.title AS chat_title, c.source, c.updated
                    FROM messages m
                    LEFT JOIN chats c ON m.chat_id = c.id
                    WHERE m.chat_id IN ({ph})
                      AND COALESCE(m.role, '') != 'user'
                    ORDER BY c.updated DESC, m.idx DESC
                    LIMIT ?
                    """,
                    (*cand_cids, max_messages * 2),
                ).fetchall()
            for r in msg_rows:
                raw_text = _row_val(r, "text", 2)
                text = decompress_text(raw_text) if raw_text is not None else ""
                if not text:
                    continue
                r_idx = _row_val(r, "idx", 0)
                r_chat_id = _row_val(r, "chat_id", 1)
                r_chat_title = _row_val(r, "chat_title", 3)
                r_source = _row_val(r, "source", 4)
                r_updated = _row_val(r, "updated", 5)
                for raw_name, desc, skill_md in _extract_skill_blocks(text, require_fence=True):
                    slug = _safe_slug(raw_name)
                    key = slug.lower()
                    if key in seen:
                        continue
                    seen[key] = {
                        "slug": slug,
                        "name": raw_name,
                        "description": desc,
                        "source": "archive:chat",
                        "path": f"archive:chat:{r_chat_id}:{r_idx}",
                        "uri": f"skill://{slug}",
                        "chat_id": str(r_chat_id or ""),
                        "chat_title": str(r_chat_title or ""),
                        "platform": str(r_source or ""),
                        "updated": str(r_updated or ""),
                        "has_resources": False,
                        "resource_files": [],
                        "bytes": len(skill_md.encode("utf-8")),
                        "_content": skill_md,
                    }
        except sqlite3.OperationalError as exc:
            _log.debug("skills_library: chunks_fts scan skipped: %s", exc)
        except Exception as exc:
            _log.warning("skills_library: chunks_fts scan failed: %s", exc)

        return list(seen.values())
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def _scan_dir(base: Path, source_label: str) -> List[Dict[str, Any]]:
    """Scans a skills directory for `<slug>/SKILL.md` or `<slug>.md` entries."""
    out: List[Dict[str, Any]] = []
    if not base.exists() or not base.is_dir():
        return out
    try:
        entries = sorted(base.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return out

    for entry in entries:
        if entry.name.startswith("."):
            continue
        skill_md: Optional[Path] = None
        skill_root: Optional[Path] = None
        slug = ""
        if entry.is_dir():
            cand = entry / "SKILL.md"
            if not cand.exists():
                cand = entry / "skill.md"
            if cand.exists() and cand.is_file():
                skill_md = cand
                skill_root = entry
                slug = entry.name
        elif entry.is_file() and entry.suffix.lower() == ".md" and entry.name.lower() != "readme.md":
            skill_md = entry
            skill_root = None
            slug = entry.stem

        if not skill_md:
            continue

        try:
            text = skill_md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        name, desc = _parse_frontmatter(text, slug)
        resources: List[str] = []
        if skill_root is not None:
            for sub in sorted(skill_root.rglob("*")):
                if sub.is_file() and sub != skill_md and not any(p.startswith(".") for p in sub.relative_to(skill_root).parts):
                    resources.append(str(sub.relative_to(skill_root)).replace("\\", "/"))

        out.append({
            "slug": slug,
            "name": name,
            "description": desc,
            "source": source_label,
            "path": str(skill_md),
            "uri": f"skill://{slug}",
            "has_resources": len(resources) > 0,
            "resource_files": resources,
            "bytes": len(text.encode("utf-8")),
        })
    return out


def _copy_skill_dir_or_file(src_md: Path, dest_dir: Path, dest_md: Path) -> None:
    """Copy a skill directory or standalone .md file safely, ignoring hidden/cache dirs."""
    try:
        if src_md.name.lower() == "skill.md":
            if src_md.parent.resolve() != dest_dir.resolve():
                shutil.copytree(src_md.parent, dest_dir, dirs_exist_ok=True, ignore=_COPYTREE_IGNORE)
            if not dest_md.exists() and (dest_dir / "skill.md").exists():
                shutil.copy2(dest_dir / "skill.md", dest_md)
        else:
            if src_md.resolve() != dest_md.resolve():
                shutil.copy2(src_md, dest_md)
    except shutil.SameFileError:
        pass


def _materialize_item_into_library(item: Dict[str, Any], lib_dir: Path, overwrite: bool = False) -> Tuple[bool, str]:
    """Copies a single discovered skill item into `<lib_dir>/<slug>/SKILL.md` (+ resources)."""
    try:
        slug = _safe_slug(item.get("slug") or item.get("name") or "")
    except ValueError:
        return False, "invalid_slug"

    dest_dir = lib_dir / slug
    dest_md = dest_dir / "SKILL.md"
    if dest_md.exists() and not overwrite:
        return False, "exists"

    src_label = str(item.get("source") or "")
    dest_dir.mkdir(parents=True, exist_ok=True)
    if src_label.startswith("archive:") or "_content" in item:
        body = str(item.get("_content") or "").strip()
        if not body:
            return False, "empty"
        dest_md.write_text(body + "\n", encoding="utf-8")
        if src_label == "ingest:skill_card":
            try:
                (dest_dir / ".source").write_text("ingest:skill_card", encoding="utf-8")
            except OSError:
                pass
        return True, str(dest_md)

    src_md = Path(str(item.get("path") or ""))
    if not src_md.exists() or not src_md.is_file():
        return False, "missing_source"

    _copy_skill_dir_or_file(src_md, dest_dir, dest_md)
    return True, str(dest_md)


def harvest_all_skills(
    overwrite: bool = False,
    include_bundled: bool = True,
    include_local_agents: bool = True,
    include_archive: bool = True,
    skills_dir: Optional[Path] = None,
    db_path: Optional[Path] = None,
    bundled_dir: Optional[Path] = None,
    agent_dirs: Optional[Dict[str, Path]] = None,
) -> Dict[str, Any]:
    """
    Materializes real copies of ALL discovered skills (local coding agent folders,
    bundled mcp_skill_pack, archived YAML canvases, scraped Gemini Skill Cards,
    and fenced SKILL.md chat blocks) into `<ROOT>/skills/<slug>/SKILL.md`.
    Never overwrites existing library copies unless `overwrite=True`.
    """
    lib_dir = Path(skills_dir) if skills_dir is not None else SKILLS_DIR
    lib_dir.mkdir(parents=True, exist_ok=True)

    candidates: List[Dict[str, Any]] = []
    if include_local_agents:
        dirs_map = agent_dirs if agent_dirs is not None else DEFAULT_AGENT_DIRS
        for agent_name, agent_dir in dirs_map.items():
            candidates.extend(_scan_dir(Path(agent_dir), agent_name))

    b_dir = Path(bundled_dir) if bundled_dir is not None else BUNDLED_MCP_SKILLS_DIR
    if include_bundled and b_dir.is_dir():
        candidates.extend(_scan_dir(b_dir, "mcp_skill_pack"))

    if include_archive:
        candidates.extend(_scan_archive_db(db_path=db_path))

    harvested: List[Dict[str, Any]] = []
    skipped = 0
    by_source: Dict[str, int] = {}
    seen_slugs: set[str] = set()

    for item in candidates:
        try:
            slug = _safe_slug(item.get("slug") or item.get("name") or "")
        except ValueError:
            continue
        if slug in seen_slugs:
            continue
        seen_slugs.add(slug)

        ok, dest_or_reason = _materialize_item_into_library(item, lib_dir, overwrite=overwrite)
        if ok:
            src = str(item.get("source") or "unknown")
            by_source[src] = by_source.get(src, 0) + 1
            harvested.append({
                "slug": slug,
                "name": item.get("name") or slug,
                "source": src,
                "dest": dest_or_reason,
            })
        else:
            skipped += 1

    total_in_lib = len(_scan_dir(lib_dir, "library"))
    return {
        "ok": True,
        "skills_dir": str(lib_dir),
        "harvested_count": len(harvested),
        "skipped_count": skipped,
        "total_in_library": total_in_lib,
        "by_source": by_source,
        "harvested": harvested,
    }


def harvest_from_payload(
    payload: Dict[str, Any],
    overwrite: bool = False,
    skills_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Real-time skill scraper run on every incoming `/api/ingest/chat` payload.
    Extracts Gemini inline Skill Cards, YAML SKILL.md canvases, and fenced SKILL.md
    assistant turns and immediately saves copies into `<ROOT>/skills/<slug>/SKILL.md`.
    """
    if not isinstance(payload, dict):
        return {"ok": True, "harvested_count": 0, "harvested": []}

    lib_dir = Path(skills_dir) if skills_dir is not None else SKILLS_DIR
    lib_dir.mkdir(parents=True, exist_ok=True)

    harvested: List[Dict[str, Any]] = []
    seen_slugs: set[str] = set()

    def _try_save(slug: str, raw_name: str, full_md: str, src_tag: str) -> None:
        if slug in seen_slugs:
            return
        seen_slugs.add(slug)
        ok, dest = _materialize_item_into_library(
            {"slug": slug, "name": raw_name, "source": src_tag, "_content": full_md},
            lib_dir,
            overwrite=overwrite,
        )
        if ok:
            harvested.append({"slug": slug, "name": raw_name, "source": src_tag, "dest": dest})

    # 1. Canvases (inline skill cards + YAML SKILL.md canvases)
    for cv in payload.get("canvases") or []:
        if not isinstance(cv, dict):
            continue
        cid = str(cv.get("id") or "")
        ctype = str(cv.get("type") or "").lower()
        ctitle = str(cv.get("title") or "")
        ccontent = str(cv.get("content") or "")
        if not ccontent:
            continue

        if ctype in ("skill_ref", "file_ref"):
            continue
        is_card = cid.startswith(("skill-card-", "claude-skill-", "chatgpt-skill-")) or ctype == "skill"
        if is_card:
            parsed = _skill_md_from_card(ctitle, ccontent, allow_placeholder=True)
            if parsed:
                slug, raw_name, _desc, full_md = parsed
                if slug in {"delete-draft", "discard-draft", "edit-draft", "send-email", "cancel", "copy-code", "run-command"}:
                    continue
                dest_dir = lib_dir / slug
                dest_md = dest_dir / "SKILL.md"
                source_marker = dest_dir / ".source"
                if dest_md.exists():
                    try:
                        existing_md = dest_md.read_text(encoding="utf-8", errors="replace").strip()
                        if existing_md == full_md.strip():
                            seen_slugs.add(slug)
                            continue
                    except OSError:
                        pass
                should_overwrite = overwrite
                if not should_overwrite and dest_md.exists():
                    try:
                        existing_src = source_marker.read_text(encoding="utf-8", errors="replace").strip() if source_marker.is_file() else ""
                        if existing_src == "ingest:skill_card":
                            should_overwrite = True
                    except OSError:
                        pass
                if slug not in seen_slugs:
                    seen_slugs.add(slug)
                    ok, dest = _materialize_item_into_library(
                        {"slug": slug, "name": raw_name, "source": "ingest:skill_card", "_content": full_md},
                        lib_dir,
                        overwrite=should_overwrite,
                    )
                    if ok:
                        harvested.append({"slug": slug, "name": raw_name, "source": "ingest:skill_card", "dest": dest})
                continue

        for raw_name, _desc, full_md in _extract_skill_blocks(ccontent, require_fence=False):
            _try_save(_safe_slug(raw_name), raw_name, full_md, "ingest:canvas")

    # 2. Assistant messages with fenced SKILL.md blocks
    for msg in payload.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "").lower()
        if role == "user":
            continue
        text = str(msg.get("text") or msg.get("content") or "")
        if not text:
            continue
        for raw_name, _desc, full_md in _extract_skill_blocks(text, require_fence=True):
            _try_save(_safe_slug(raw_name), raw_name, full_md, "ingest:chat")

    return {
        "ok": True,
        "harvested_count": len(harvested),
        "harvested": harvested,
    }


def _collect_all_skills(
    include_local_agents: bool = True,
    include_archive: bool = True,
    skills_dir: Optional[Path] = None,
    db_path: Optional[Path] = None,
) -> Tuple[Path, List[Dict[str, Any]]]:
    lib_dir = Path(skills_dir) if skills_dir is not None else SKILLS_DIR
    lib_dir.mkdir(parents=True, exist_ok=True)

    seen: Dict[str, Dict[str, Any]] = {}
    for item in _scan_dir(lib_dir, "library"):
        try:
            key = _safe_slug(item["name"])
        except ValueError:
            key = item["slug"].lower()
        seen[key] = item

    if include_local_agents:
        for agent_name, agent_dir in DEFAULT_AGENT_DIRS.items():
            for item in _scan_dir(agent_dir, agent_name):
                try:
                    key = _safe_slug(item["name"])
                except ValueError:
                    key = item["slug"].lower()
                if key not in seen:
                    seen[key] = item

    # Also discover bundled MCP skill pack (mcp_skill_pack/skills) when using default skills_dir
    if skills_dir is None and BUNDLED_MCP_SKILLS_DIR.is_dir():
        for item in _scan_dir(BUNDLED_MCP_SKILLS_DIR, "mcp_skill_pack"):
            try:
                key = _safe_slug(item["name"])
            except ValueError:
                key = item["slug"].lower()
            if key not in seen:
                seen[key] = item

    if include_archive:
        for item in _scan_archive_db(db_path=db_path):
            key = item["slug"].lower()
            if key not in seen:
                seen[key] = item

    def _rank(s: Dict[str, Any]) -> Tuple[int, str]:
        src = s["source"]
        prio = 0 if src == "library" else (2 if src.startswith("archive:") else 1)
        return (prio, s["name"].lower())

    return lib_dir, sorted(seen.values(), key=_rank)


def list_skills(
    query: str = "",
    include_local_agents: bool = True,
    include_archive: bool = True,
    skills_dir: Optional[Path] = None,
    db_path: Optional[Path] = None,
    limit: int = 50,
    compact: bool = True,
) -> Dict[str, Any]:
    """Lists all skills in the central library, local agent folders, and archived canvases/chats."""
    lib_dir, raw_skills = _collect_all_skills(
        include_local_agents=include_local_agents,
        include_archive=include_archive,
        skills_dir=skills_dir,
        db_path=db_path,
    )
    skills = [{k: v for k, v in s.items() if k != "_content"} for s in raw_skills]

    q = (query or "").strip().lower()
    if q:
        skills = [
            s for s in skills
            if q in s["name"].lower() or q in s["slug"].lower() or q in s["description"].lower()
        ]
    total_count = len(skills)
    lim = min(200, max(1, int(limit or 50)))
    skills = skills[:lim]
    if compact:
        skills = [{k: v for k, v in s.items() if k != "resource_files"} for s in skills]

    out: Dict[str, Any] = {
        "skills_dir": str(lib_dir),
        "count": total_count,
        "returned": len(skills),
        "skills": skills,
    }
    if total_count > len(skills):
        out["truncated"] = True
    return out


def get_skill(
    name: str,
    include_resources: bool = False,
    include_local_agents: bool = True,
    include_archive: bool = True,
    skills_dir: Optional[Path] = None,
    db_path: Optional[Path] = None,
    max_chars: int = 24000,
    max_resource_chars: int = 32000,
) -> Dict[str, Any]:
    """Returns verbatim SKILL.md content (+ optional bundled resources) ready to install."""
    target = (name or "").strip().lower()
    target_no_prefix = re.sub(r"^(user:|plugin:|system:)", "", target)
    if not target_no_prefix:
        return {"ok": False, "error": "Skill name is required."}

    _, all_skills = _collect_all_skills(
        include_local_agents=include_local_agents,
        include_archive=include_archive,
        skills_dir=skills_dir,
        db_path=db_path,
    )
    match: Optional[Dict[str, Any]] = None
    for s in all_skills:
        if s["name"].lower() == target_no_prefix or s["slug"].lower() == target_no_prefix:
            match = s
            break
    if match is None:
        for s in all_skills:
            if target_no_prefix in s["name"].lower() or target_no_prefix in s["slug"].lower():
                match = s
                break

    if match is None:
        return {
            "ok": False,
            "error": f"Skill not found: {name}",
            "available": [s["name"] for s in all_skills],
        }

    cap = min(48000, max(1000, int(max_chars or 24000)))
    res_cap = min(64000, max(2000, int(max_resource_chars or 32000)))
    used_res = 0
    res_skipped = []
    resources_out: Dict[str, str] = {}
    if match["source"].startswith("archive:"):
        content = str(match.get("_content") or "")
    else:
        skill_md = Path(match["path"])
        content = skill_md.read_text(encoding="utf-8", errors="replace")
        if include_resources and match["has_resources"]:
            skill_root = skill_md.parent
            for rel in match["resource_files"]:
                fp = skill_root / rel
                if fp.is_file() and fp.suffix.lower() in TEXT_EXTS and fp.stat().st_size <= MAX_RESOURCE_BYTES:
                    try:
                        txt_r = fp.read_text(encoding="utf-8", errors="replace")
                        rem = res_cap - used_res
                        if rem <= 0:
                            res_skipped.append(rel)
                            continue
                        if len(txt_r) > rem:
                            txt_r = txt_r[:rem] + f"\n...[truncated at {res_cap} total resource chars]..."
                            res_skipped.append(rel)
                        resources_out[rel] = txt_r
                        used_res += len(txt_r)
                    except OSError:
                        pass

    content_trunc = len(content) > cap
    if content_trunc:
        content = content[:cap] + f"\n...[SKILL.md truncated at {cap} chars]..."

    res_out: Dict[str, Any] = {
        "ok": True,
        "name": match["name"],
        "slug": match["slug"],
        "description": match["description"],
        "source": match["source"],
        "uri": match["uri"],
        "content": content,
        "truncated": content_trunc,
        "resource_files": match["resource_files"],
        "resources": resources_out if include_resources else {},
        "install_hint": (
            "Pass `content` verbatim to your client's native skill installer "
            "(e.g., Gemini skills:save_skill, or save to ~/.claude/skills/<slug>/SKILL.md) "
            "or call harvest_skills to materialize all skills into the central skills/ folder."
        ),
    }
    if res_skipped:
        res_out["resources_skipped"] = res_skipped
    return res_out


def save_skill_to_library(
    name: str,
    content: str,
    description: str = "",
    resources: Optional[Dict[str, str]] = None,
    overwrite: bool = False,
    skills_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Saves a SKILL.md (and optional resource files) into Chat Context's central skills library."""
    slug = _safe_slug(name)
    lib_dir = Path(skills_dir) if skills_dir is not None else SKILLS_DIR
    target_dir = lib_dir / slug
    skill_md = target_dir / "SKILL.md"

    if skill_md.exists() and not overwrite:
        return {
            "ok": False,
            "status": "already_exists",
            "name": slug,
            "path": str(skill_md),
            "error": f"Skill '{slug}' already exists in library. Pass overwrite=True to update it.",
        }

    body = (content or "").strip()
    if not body:
        return {"ok": False, "error": "Skill content cannot be empty."}

    if not re.match(r"^\s*---\s*\r?\n.*?\r?\n---", body, re.DOTALL):
        desc_line = (description or f"Reusable skill: {slug}").replace("\n", " ").strip()
        body = f"---\nname: {slug}\ndescription: {_yaml_quote(desc_line)}\n---\n\n{body}\n"
    else:
        body = body + "\n"

    target_dir.mkdir(parents=True, exist_ok=True)
    skill_md.write_text(body, encoding="utf-8")

    saved_resources: List[str] = []
    target_root = target_dir.resolve()
    if resources:
        for rel_path, res_text in resources.items():
            clean_rel = rel_path.replace("\\", "/").lstrip("/")
            if ".." in clean_rel.split("/"):
                continue
            dest = (target_dir / clean_rel).resolve()
            if not dest.is_relative_to(target_root):
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(str(res_text), encoding="utf-8")
            saved_resources.append(clean_rel)

    parsed_name, parsed_desc = _parse_frontmatter(body, slug)
    return {
        "ok": True,
        "status": "updated" if overwrite else "created",
        "name": parsed_name,
        "slug": slug,
        "description": parsed_desc,
        "path": str(skill_md),
        "uri": f"skill://{slug}",
        "saved_resources": saved_resources,
    }


def sync_skills_to_local_agents(
    targets: Optional[List[str]] = None,
    skill_names: Optional[List[str]] = None,
    overwrite: bool = True,
    include_archive: bool = False,
    skills_dir: Optional[Path] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Mirrors skills from Chat Context's central library (and optionally archive) into local agent folders."""
    lib_dir = Path(skills_dir) if skills_dir is not None else SKILLS_DIR
    lib_skills = _scan_dir(lib_dir, "library")
    if include_archive:
        seen_slugs = {s["slug"].lower() for s in lib_skills}
        for s in _scan_archive_db(db_path=db_path):
            if s["slug"].lower() not in seen_slugs:
                lib_skills.append(s)
                seen_slugs.add(s["slug"].lower())

    if skill_names:
        wanted = {n.strip().lower() for n in skill_names}
        lib_skills = [s for s in lib_skills if s["name"].lower() in wanted or s["slug"].lower() in wanted]

    chosen_targets = targets or ["claude", "antigravity", "cursor"]
    synced: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []

    allowed_roots = [
        p.resolve()
        for p in (
            *DEFAULT_AGENT_DIRS.values(),
            DATA_ROOT,
            Path.home(),
            Path(tempfile.gettempdir()),
        )
    ]

    for t in chosen_targets:
        t_raw = (t or "").strip()
        t_key = t_raw.lower()
        if t_key in DEFAULT_AGENT_DIRS:
            dest_base = DEFAULT_AGENT_DIRS[t_key].resolve()
        else:
            cand_path = Path(t_raw).expanduser()
            if ".." in cand_path.parts:
                raise ValueError(f"Invalid sync target path (traversal rejected): {t_raw}")
            dest_base = cand_path.resolve()
            if not any(dest_base == root or root in dest_base.parents for root in allowed_roots):
                raise ValueError(f"Sync target path outside allowed directories: {dest_base}")
        dest_base.mkdir(parents=True, exist_ok=True)

        for s in lib_skills:
            dest_dir = (dest_base / s["slug"]).resolve()
            if dest_base not in dest_dir.parents:
                raise ValueError(f"Refusing to write skill outside target root: {dest_dir}")
            dest_md = dest_dir / "SKILL.md"
            if dest_md.exists() and not overwrite:
                skipped.append({"target": t, "skill": s["slug"], "reason": "exists"})
                continue
            dest_dir.mkdir(parents=True, exist_ok=True)
            if s["source"].startswith("archive:"):
                dest_md.write_text(str(s.get("_content") or "").strip() + "\n", encoding="utf-8")
            else:
                src_md = Path(s["path"])
                _copy_skill_dir_or_file(src_md, dest_dir, dest_md)
            synced.append({"target": t, "skill": s["slug"], "dest": str(dest_md)})

    return {
        "ok": True,
        "synced_count": len(synced),
        "skipped_count": len(skipped),
        "synced": synced,
        "skipped": skipped,
    }
