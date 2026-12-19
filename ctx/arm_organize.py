"""ARM-harvested organization, VFT tagging, delta summarization, safe ZIP upload, and message-level prompt matching."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import sqlite3
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ─── VFT 16-Category Taxonomy (harvested from ARM, typo fixed) ───────────────

VFT_TAG_CATEGORIES: dict[str, list[str]] = {
    "Logic": ["Logic", "Mathematics", "Computation", "Maths", "Order", "Structured Order", "Algorithms", "Systems", "Calculus", "Algebra", "Geometry", "Statistics", "Programming", "Proofs", "Axioms", "Deduction", "Framework", "Hierarchy"],
    "Spirituality": ["Spirituality", "Mysticism", "Transcendence", "Faith", "Esotericism", "Metaphysical", "Occult", "Meditation", "Divinity", "Enlightenment", "Sacred", "Etheric", "Awakening", "Karma"],
    "Religion": ["Religion", "Theology", "Doctrine", "Charity", "Dogma", "Scripture", "Ritual", "Church", "Temple", "Creed", "Orthodoxy", "Worship", "Priesthood", "Canon", "Denomination"],
    "Cognition": ["Cognition", "Reason", "Intellect", "Intelligence", "Hope", "Thought", "Awareness", "Perception", "Sentience", "Rationality", "Neurology", "Neuroscience", "Idea", "Mental", "Focus"],
    "Physics": ["Physics", "Mechanics", "Matter", "Objectivity", "Thermodynamics", "Quantum", "Relativity", "Optics", "Gravity", "Energy", "Kinetics", "Particle", "Forces", "Dynamics", "Astrophysics", "Material"],
    "Metaphysics": ["Metaphysics", "Ontology", "Cosmology", "Imagination", "Existentialism", "Phenomenon", "Abstract", "Aether", "Reality-Theory", "Void", "First-Principles", "Archetypes"],
    "Ethics": ["Ethics", "Morality", "Values", "Emotional-physics", "Temperance", "Philosophy", "Virtue", "Deontology", "Utilitarianism", "Axiology", "Righteousness", "Code", "Integrity", "Moral-Compass", "Dilemma"],
    "Knowledge": ["Knowledge", "Epistemology", "Education", "Learning", "Prudence", "Information", "Data", "Wisdom", "Scholarship", "Academia", "Pedagogy", "Instruction", "Curriculum", "Study", "Literacy"],
    "Society": ["Community", "Civic", "Public", "Society", "Social", "Populace", "Tribe", "Village", "Group", "Collective", "Fellowship", "Network", "Neighborhood", "Cohort", "Population"],
    "Sociology": ["Sociology", "Culture", "Anthropology", "Empathy", "Demographics", "Ethnography", "Social-Structures", "Customs", "Traditions", "Human-Ecology", "Interpersonal", "Norms", "Kinship"],
    "Conscience": ["Conscience", "Judgment", "Principles", "Internal Judgment", "Justice", "Guilt", "Inner-Voice", "Fairness", "Law", "Jurisprudence", "Equity", "Conviction", "Rectitude", "Accountability"],
    "The World": ["Nature", "Ecology", "Environment", "The World", "Fortitude", "Biology", "Zoology", "Botany", "Biosphere", "Earth", "Ecosystem", "Natural-World", "Flora", "Fauna", "Wilderness", "Geology", "Climate"],
    "Psychology": ["Psychology", "Mind", "Behavior", "Understanding", "Psychiatry", "Therapy", "Psychoanalysis", "Emotion", "Trauma", "Personality", "Subconscious", "Mental-Health", "Affect", "Neuroscience"],
    "Communication": ["Communication", "Expression", "Linguistics", "Language", "Connection", "Discourse", "Dialogue", "Semantics", "Syntax", "Rhetoric", "Media", "Transmission", "Interaction", "Speech", "Writing", "Symbology"],
    "History": ["History", "Chronology", "Record", "Context", "Antiquity", "Archives", "Heritage", "Past", "Timeline", "Archaeology", "Paleontology", "Genealogy", "Epoch", "Era", "Annals", "Historiography"],
    "Reality": ["Reality", "Existence", "Actuality", "Truth", "Fact", "Objective-Truth", "Present", "Universe", "Cosmos", "Material-World", "Being", "Verity", "Tangibility", "Substantive"],
}

VFT_CATEGORY_DEFINITIONS: dict[str, str] = {
    "Logic": "Generalizes the pure intersection of concept and order; foundational logic, absolute rules, algorithms, and deductive systems.",
    "Spirituality": "Generalizes the localization of faith and belief in the abstract; internal search for unseen meaning, mysticism, and transcendence.",
    "Religion": "Generalizes the structural application of faith; applied structure of moral order, theology, rituals, and institutional belief systems.",
    "Cognition": "Generalizes the purpose and nature of sentience; mechanisms of thought, rationality, intellect, and integrated conviction.",
    "Physics": "Generalizes the tangible mechanics of objects; objective fact, matter, energy, thermodynamics, and observable universal laws.",
    "Metaphysics": "Generalizes the spatial and operational abstraction of existence; ontology, first principles, cosmology, and theoretical possibility.",
    "Ethics": "Generalizes the applied temperament of morality; benefit dynamics, emotional mastery, values, deontology, and behavioral codes.",
    "Knowledge": "Generalizes the purpose of applied prudence; subjective modeling, epistemology, education, empirical data, and scholarly wisdom.",
    "Society": "Generalizes the objective manifestation of community; collective structures, civic organization, populaces, and cooperative networks.",
    "Sociology": "Generalizes the spatial mapping of empathy and culture; demographics, human ecology, traditions, and social group dynamics.",
    "Conscience": "Generalizes the applied mechanics of justice; internal and systemic judgment, equity, jurisprudence, and personal accountability.",
    "The World": "Generalizes the purpose and locus of natural fortitude; observable physical environment, biosphere, ecology, and natural reality.",
    "Psychology": "Generalizes the objective study of understanding; empirical and therapeutic approach to mind, behavior, trauma, and emotion.",
    "Communication": "Generalizes the localized connection of expression; shared meaning, interactive transmission of ideas, language, and media.",
    "History": "Generalizes the applied context of the past; chronological record of action, antiquity, timelines, heritage, and historiography.",
    "Reality": "Generalizes the ultimate purpose of truth; integrated alignment of absolute existence, fact, objective presence, and cosmos.",
}

GENERAL_TAG_CATEGORIES: dict[str, list[str]] = {
    "Engineering": ["Architecture", "Backend", "Frontend", "Database", "DevOps", "Testing", "Performance", "Security", "API", "MCP"],
    "Product": ["Feature", "UX", "Design", "Roadmap", "Spec", "Bug", "Pitch", "Release"],
    "Research": ["Benchmark", "Experiment", "Theory", "Paper", "Literature", "Analysis", "Prototype"],
    "Writing": ["Draft", "Email", "Documentation", "Story", "Essay", "Notes", "Summary"],
    "Operations": ["Planning", "Workflow", "Automation", "Finance", "Legal", "Personal"],
}

_TEXT_EXTS = {
    ".md", ".txt", ".py", ".js", ".ts", ".tsx", ".jsx", ".json", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".html", ".css", ".sql", ".sh", ".bat", ".ps1",
    ".csv", ".xml", ".rs", ".go", ".java", ".kt", ".c", ".cpp", ".h",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _slug(s: str, max_len: int = 48) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (s or "").strip().lower()).strip("_")
    return (cleaned or "item")[:max_len]


def ensure_organize_columns(con: sqlite3.Connection) -> None:
    """Idempotently add ARM-harvested summary/tag/project columns to chats and canvases."""
    chat_cols = {r[1] for r in con.execute("PRAGMA table_info(chats)")}
    for col, col_def in [
        ("summary", "TEXT DEFAULT ''"),
        ("topics_json", "TEXT DEFAULT ''"),
        ("tags_json", "TEXT DEFAULT '{}'"),
        ("project_name", "TEXT DEFAULT ''"),
        ("summarized_at", "TEXT DEFAULT ''"),
    ]:
        if col not in chat_cols:
            con.execute(f"ALTER TABLE chats ADD COLUMN {col} {col_def}")

    con.execute("CREATE INDEX IF NOT EXISTS idx_chats_project ON chats(project_name, updated DESC)")
    from .db import find_table_schema
    cv_schema = find_table_schema(con, "canvases")
    if cv_schema:
        canvas_cols = {r[1] for r in con.execute(f'PRAGMA "{cv_schema}".table_info(canvases)')}
        for col, col_def in [
            ("summary", "TEXT DEFAULT ''"),
            ("tags_json", "TEXT DEFAULT '{}'"),
            ("project_name", "TEXT DEFAULT ''"),
            ("first_seen", "TEXT DEFAULT ''"),
            ("summarized_at", "TEXT DEFAULT ''"),
        ]:
            if col not in canvas_cols:
                con.execute(f'ALTER TABLE "{cv_schema}".canvases ADD COLUMN {col} {col_def}')
        con.execute(f'CREATE INDEX IF NOT EXISTS "{cv_schema}".idx_canvases_project ON canvases(project_name, updated DESC)')
    con.commit()


def _taxonomy_path(root_dir: Path) -> Path:
    return Path(root_dir) / "data" / "taxonomy.json"


def get_taxonomy(root_dir: Path, preset: str = "general") -> dict[str, Any]:
    """Return active tag taxonomy (VFT or general) merged with any learned custom sub-tags."""
    p_low = (preset or "general").strip().lower()
    if p_low != "vft":
        base_cats = {k: list(v) for k, v in GENERAL_TAG_CATEGORIES.items()}
        defs = {k: f"General category: {k}" for k in base_cats}
    else:
        base_cats = {k: list(v) for k, v in VFT_TAG_CATEGORIES.items()}
        defs = dict(VFT_CATEGORY_DEFINITIONS)

    tpath = _taxonomy_path(root_dir)
    if tpath.exists():
        try:
            saved = json.loads(tpath.read_text(encoding="utf-8"))
            custom = saved.get("custom_subtags") or {}
            for cat, subs in custom.items():
                if cat in base_cats and isinstance(subs, list):
                    for s in subs:
                        s_str = str(s).strip()
                        if s_str and s_str not in base_cats[cat]:
                            base_cats[cat].append(s_str)
                elif isinstance(subs, list) and p_low == "custom":
                    base_cats[cat] = [str(s).strip() for s in subs if str(s).strip()]
        except Exception:
            pass

    return {
        "preset": p_low,
        "categories": base_cats,
        "definitions": defs,
        "tag_schema": {
            "canvases": {"summary": "1-3 sentences", "tags": {"CategoryName": ["subtag1", "subtag2"]}, "project_name": "optional project bucket"},
            "chats": {
                "summary": "1-3 sentence overview",
                "topics": [{"name": "Topic", "summary": "2 lines", "aspects": [{"name": "Aspect", "summary": "1 line"}]}],
                "tags": {"CategoryName": ["subtag1", "subtag2"]},
                "project_name": "optional project bucket",
            },
        },
    }


def _record_custom_subtags(root_dir: Path, tags_obj: dict[str, list[str]]) -> None:
    if not tags_obj:
        return
    tpath = _taxonomy_path(root_dir)
    tpath.parent.mkdir(parents=True, exist_ok=True)
    saved: dict[str, Any] = {}
    if tpath.exists():
        try:
            saved = json.loads(tpath.read_text(encoding="utf-8"))
        except Exception:
            saved = {}
    custom = saved.setdefault("custom_subtags", {})
    changed = False
    for cat, subs in tags_obj.items():
        if not isinstance(subs, list):
            continue
        known = set(VFT_TAG_CATEGORIES.get(cat, [])) | set(GENERAL_TAG_CATEGORIES.get(cat, [])) | set(custom.get(cat, []))
        for s in subs:
            s_str = str(s).strip()
            if s_str and s_str not in known:
                custom.setdefault(cat, []).append(s_str)
                known.add(s_str)
                changed = True
    if changed:
        tpath.write_text(json.dumps(saved, indent=2, ensure_ascii=False), encoding="utf-8")


def _normalize_tags(raw_tags: Any) -> dict[str, list[str]]:
    if not raw_tags:
        return {}
    if isinstance(raw_tags, str):
        try:
            raw_tags = json.loads(raw_tags)
        except Exception:
            parts = [p.strip() for p in raw_tags.split(",") if p.strip()]
            return {"General": parts} if parts else {}
    if isinstance(raw_tags, list):
        clean = [str(x).strip() for x in raw_tags if str(x).strip()]
        return {"General": clean} if clean else {}
    if isinstance(raw_tags, dict):
        out: dict[str, list[str]] = {}
        for k, v in raw_tags.items():
            ck = str(k).strip()
            if not ck:
                continue
            if isinstance(v, list):
                out[ck] = [str(x).strip() for x in v if str(x).strip()]
            elif isinstance(v, str) and v.strip():
                out[ck] = [v.strip()]
            else:
                out[ck] = []
        return out
    return {}


def queue_unsummarized(
    con: sqlite3.Connection,
    kind: str = "canvases",
    limit: int = 20,
    project: str = "",
    workspace: str = "",
    include_stale: bool = True,
    preview_chars: int = 1200,
) -> dict[str, Any]:
    """Delta-only queue of canvases or chats missing summaries/tags or updated since last summary."""
    ensure_organize_columns(con)
    k = (kind or "canvases").strip().lower()
    lim = min(50, max(1, int(limit or 20)))
    prev_cap = min(4000, max(200, int(preview_chars or 1200)))

    if k in ("canvas", "canvases"):
        where = ["LOWER(COALESCE(type, '')) != 'gdrive_link'", "(COALESCE(summary, '') = '' OR COALESCE(tags_json, '{}') IN ('', '{}')" + (" OR (COALESCE(summarized_at, '') != '' AND updated > summarized_at))" if include_stale else ")")]
        params: list[Any] = []
        if project:
            where.append("LOWER(COALESCE(project_name, '')) = ?")
            params.append(project.strip().lower())
        if workspace:
            where.append("workspace = ?")
            params.append(workspace.strip())
        from .db import resolve_canvas_content
        raw_rows = con.execute(
            f"SELECT id, chat_id, title, type, workspace, project_name, updated, first_seen, summarized_at, "
            f"file_path, content "
            f"FROM canvases WHERE {' AND '.join(where)} ORDER BY updated DESC LIMIT ?",
            (*params, lim),
        ).fetchall()
        rows = []
        for rr in raw_rows:
            rd = dict(rr)
            full_txt = resolve_canvas_content(rd.pop("file_path", None), rd.pop("content", None))
            rd["preview"] = full_txt[:prev_cap]
            rd["content_chars"] = len(full_txt)
            rows.append(rd)
        total_pending = con.execute(
            f"SELECT COUNT(*) FROM canvases WHERE {' AND '.join(where)}",
            params,
        ).fetchone()[0]
        return {
            "kind": "canvases",
            "total_pending": int(total_pending),
            "returned": len(rows),
            "instructions": (
                "For each item below, write a concise 1-3 sentence summary, 2-5 general lowercase/short tags "
                "(e.g. [\"architecture\", \"mcp\", \"ui\"] or {\"Engineering\": [\"MCP\"]}), and an optional project_name. "
                "Then persist all annotations in one batch call: "
                "canvases(mode=\"save_annotation\", items=[{\"target_type\": \"canvas\", \"target_id\": id, "
                "\"summary\": \"...\", \"tags\": [...], \"project_name\": \"...\"}])."
            ),
            "items": [dict(r) for r in rows],
        }

    # Chats queue
    where = ["(COALESCE(summary, '') = '' OR COALESCE(tags_json, '{}') IN ('', '{}')" + (" OR (COALESCE(summarized_at, '') != '' AND COALESCE(updated, '') > summarized_at))" if include_stale else ")")]
    params = []
    if project:
        where.append("LOWER(COALESCE(project_name, '')) = ?")
        params.append(project.strip().lower())
    if workspace:
        where.append("workspace = ?")
        params.append(workspace.strip())
    rows = con.execute(
        f"SELECT id, source, title, started, updated, n_msgs, workspace, project_name, summarized_at "
        f"FROM chats WHERE {' AND '.join(where)} ORDER BY COALESCE(updated, started, '') DESC LIMIT ?",
        (*params, lim),
    ).fetchall()
    total_pending = con.execute(
        f"SELECT COUNT(*) FROM chats WHERE {' AND '.join(where)}",
        params,
    ).fetchone()[0]

    from .storage_codec import decompress_text

    items = []
    for r in rows:
        d = dict(r)
        # Attach a compact first + last user turn snippet so the AI doesn't have to pull full transcripts for small chats
        m_rows = con.execute(
            "SELECT idx, role, text FROM messages WHERE chat_id=? ORDER BY idx LIMIT 4",
            (r["id"],),
        ).fetchall()
        snippets = []
        used = 0
        for m in m_rows:
            t = decompress_text(m["text"]).strip()
            if not t:
                continue
            piece = f"[{m['idx']} {m['role']}] {t[:320]}"
            if used + len(piece) > prev_cap:
                break
            snippets.append(piece)
            used += len(piece)
        d["preview"] = "\n".join(snippets)
        items.append(d)

    return {
        "kind": "chats",
        "total_pending": int(total_pending),
        "returned": len(items),
        "instructions": (
            "For each chat below, focus on the human dialogue, decisions, and outcomes (not raw code dumps). "
            "Write a 1-3 sentence summary, optional topics ([{\"name\": \"...\", \"summary\": \"...\", \"aspects\": [{\"name\": \"...\", \"summary\": \"...\"}]}]), "
            "2-5 general tags, and an optional project_name. "
            "Then persist all annotations in one batch call: "
            "canvases(mode=\"save_annotation\", items=[{\"target_type\": \"chat\", \"target_id\": id, "
            "\"summary\": \"...\", \"topics\": [...], \"tags\": [...], \"project_name\": \"...\"}])."
        ),
        "items": items,
    }


def save_annotation(
    con: sqlite3.Connection,
    root_dir: Path,
    target_type: str = "",
    target_id: str = "",
    summary: str | None = None,
    topics: Any = None,
    tags: Any = None,
    project_name: str | None = None,
    items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Save AI-generated summary, topic/aspect tree, hierarchical tags, and project assignment into SQLite."""
    ensure_organize_columns(con)
    batch = items if isinstance(items, list) and items else [{
        "target_type": target_type,
        "target_id": target_id,
        "summary": summary,
        "topics": topics,
        "tags": tags,
        "project_name": project_name,
    }]

    now = _now_iso()
    updated_items = []
    errors = []

    for entry in batch:
        t_type = str(entry.get("target_type") or target_type or "canvas").strip().lower()
        t_id = str(entry.get("target_id") or entry.get("id") or "").strip()
        if not t_id:
            errors.append("Missing target_id")
            continue

        table = "canvases" if t_type in ("canvas", "canvases", "artifact") else "chats"
        exists = con.execute(f"SELECT id FROM {table} WHERE id=?", (t_id,)).fetchone()
        if not exists:
            errors.append(f"{table[:-1]} not found: {t_id}")
            continue

        sets: list[str] = []
        vals: list[Any] = []

        if entry.get("summary") is not None:
            sets.append("summary = ?")
            vals.append(str(entry["summary"]).strip())

        if entry.get("tags") is not None:
            norm_tags = _normalize_tags(entry["tags"])
            sets.append("tags_json = ?")
            vals.append(json.dumps(norm_tags, ensure_ascii=False))
            _record_custom_subtags(root_dir, norm_tags)

        if entry.get("project_name") is not None or entry.get("project") is not None:
            p_val = entry.get("project_name") if entry.get("project_name") is not None else entry.get("project")
            sets.append("project_name = ?")
            vals.append(str(p_val or "").strip())

        if table == "chats" and entry.get("topics") is not None:
            t_val = entry["topics"]
            if not isinstance(t_val, str):
                t_val = json.dumps(t_val, ensure_ascii=False)
            sets.append("topics_json = ?")
            vals.append(t_val)

        if not sets:
            errors.append(f"No annotation fields provided for {t_id}")
            continue

        sets.append("summarized_at = ?")
        vals.append(now)
        vals.append(t_id)

        con.execute(f"UPDATE {table} SET {', '.join(sets)} WHERE id=?", vals)
        updated_items.append({"target_type": table, "target_id": t_id})

    con.commit()
    return {
        "updated": len(updated_items),
        "items": updated_items,
        "errors": errors,
        "summarized_at": now,
    }


def list_by_project(
    con: sqlite3.Connection,
    kind: str = "canvases",
    project: str = "",
    tag: str = "",
    sort_by: str = "updated",
    limit: int = 50,
) -> dict[str, Any]:
    """List canvases or chats filtered by project_name and/or VFT tag/sub-tag, with project counts."""
    ensure_organize_columns(con)
    k = (kind or "canvases").strip().lower()
    table = "canvases" if k in ("canvas", "canvases", "artifact") else "chats"
    lim = min(200, max(1, int(limit or 50)))

    where = ["1=1"]
    params: list[Any] = []
    if project:
        where.append("LOWER(COALESCE(project_name, '')) = ?")
        params.append(project.strip().lower())
    if tag:
        where.append("LOWER(COALESCE(tags_json, '')) LIKE ?")
        params.append(f"%{tag.strip().lower()}%")

    order_map = {
        "updated": "COALESCE(updated, '') DESC",
        "title": "LOWER(COALESCE(title, '')) ASC",
        "project": "LOWER(COALESCE(project_name, '')) ASC, COALESCE(updated, '') DESC",
        "first_seen": ("COALESCE(NULLIF(first_seen, ''), updated, '') DESC" if table == "canvases" else "COALESCE(started, updated, '') DESC"),
        "type": ("LOWER(COALESCE(type, '')) ASC, COALESCE(updated, '') DESC" if table == "canvases" else "LOWER(COALESCE(source, '')) ASC, COALESCE(updated, '') DESC"),
    }
    order_sql = order_map.get((sort_by or "updated").strip().lower(), order_map["updated"])

    if table == "canvases":
        rows = con.execute(
            f"SELECT id, chat_id, title, type, project_name, summary, tags_json, workspace, first_seen, updated, summarized_at, file_path "
            f"FROM canvases WHERE {' AND '.join(where)} ORDER BY {order_sql} LIMIT ?",
            (*params, lim),
        ).fetchall()
    else:
        rows = con.execute(
            f"SELECT id, source, title, project_name, summary, topics_json, tags_json, workspace, started, updated, n_msgs, summarized_at "
            f"FROM chats WHERE {' AND '.join(where)} ORDER BY {order_sql} LIMIT ?",
            (*params, lim),
        ).fetchall()

    proj_rows = con.execute(
        f"SELECT COALESCE(NULLIF(project_name, ''), '(Unassigned)') AS project, COUNT(*) AS count "
        f"FROM {table} GROUP BY project ORDER BY count DESC, project ASC"
    ).fetchall()

    items_out = []
    for r in rows:
        d = dict(r)
        try:
            d["tags"] = json.loads(d.pop("tags_json") or "{}")
        except Exception:
            d["tags"] = {}
        if "topics_json" in d:
            raw_tj = d.pop("topics_json", None)
            try:
                d["topics"] = json.loads(raw_tj) if raw_tj else []
            except Exception:
                d["topics"] = []
        items_out.append(d)

    return {
        "kind": table,
        "returned": len(items_out),
        "projects": [dict(p) for p in proj_rows],
        "items": items_out,
    }


def upload_zip_artifact(
    con: sqlite3.Connection,
    root_dir: Path,
    filename: str = "",
    zip_b64: str = "",
    source_path: str = "",
    project_name: str = "",
    title: str = "",
    summary: str = "",
    tags: Any = None,
    workspace: str = "default",
    extract: bool = True,
    max_zip_mb: int = 25,
    max_uncompressed_mb: int = 60,
) -> dict[str, Any]:
    """Safely receive a ZIP archive via MCP, validate against zip-slip, store under data/mcp_uploads/, and register in canvases."""
    ensure_organize_columns(con)

    raw_bytes: bytes
    if zip_b64:
        try:
            b64_clean = zip_b64.split(",", 1)[1] if (zip_b64.startswith("data:") and "," in zip_b64) else zip_b64
            raw_bytes = base64.b64decode(b64_clean, validate=True)
        except Exception as e:
            return {"error": f"Invalid base64 zip payload: {e}"}
    elif source_path:
        from .config import get_allowed_folders
        from .db import CANVASES_DIR
        sp = Path(source_path).expanduser().resolve()
        allowed_roots = [Path(root_dir).resolve(), CANVASES_DIR.resolve(), *(p.resolve() for p in get_allowed_folders())]
        if not any(sp == r or sp.is_relative_to(r) for r in allowed_roots):
            return {"error": "source_path must be inside canvases or configured allowed_folders"}
        if not sp.exists() or not sp.is_file():
            return {"error": f"source_path not found: {source_path}"}
        if sp.suffix.lower() != ".zip":
            return {"error": "source_path must point to a .zip file"}
        max_bytes_pre = max_zip_mb * 1024 * 1024
        if sp.stat().st_size > max_bytes_pre:
            return {"error": f"ZIP exceeds max size of {max_zip_mb} MB ({sp.stat().st_size} bytes)"}
        raw_bytes = sp.read_bytes()
        if not filename:
            filename = sp.name
    else:
        return {"error": "Provide either zip_b64 (base64-encoded ZIP) or source_path"}

    max_bytes = max_zip_mb * 1024 * 1024
    if len(raw_bytes) > max_bytes:
        return {"error": f"ZIP exceeds max size of {max_zip_mb} MB ({len(raw_bytes)} bytes)"}

    safe_name = Path(filename or "upload.zip").name
    if not safe_name.lower().endswith(".zip"):
        safe_name += ".zip"
    bundle_slug = _slug(Path(safe_name).stem, max_len=48)
    proj_slug = _slug(project_name or "general", max_len=36)
    sha8 = hashlib.sha256(raw_bytes).hexdigest()[:8]

    # Validate archive & check zip-slip + bomb protection
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except zipfile.BadZipFile as e:
        return {"error": f"Invalid ZIP archive: {e}"}

    _WIN_RESERVED = frozenset(
        {"CON", "PRN", "AUX", "NUL"}
        | {f"COM{i}" for i in range(1, 10)}
        | {f"LPT{i}" for i in range(1, 10)}
    )
    seen_members: set[str] = set()
    entries: list[dict[str, Any]] = []
    total_uncompressed = 0
    max_uncompressed = max_uncompressed_mb * 1024 * 1024
    with zf:
        for info in zf.infolist():
            member = info.filename.replace("\\", "/")
            if "\x00" in member or member.startswith("/") or ".." in Path(member).parts or re.match(r"^[A-Za-z]:", member):
                return {"error": f"Blocked unsafe zip path (zip-slip): {info.filename}"}
            # Reject symlinks inside ZIP archives
            if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                return {"error": f"Blocked symlink entry in zip archive: {info.filename}"}
            for part in Path(member).parts:
                if part in ("", "."):
                    continue
                if part.endswith((".", " ")):
                    return {"error": f"Blocked unsafe zip path segment: {info.filename}"}
                stem = part.split(".", 1)[0].upper()
                if stem in _WIN_RESERVED:
                    return {"error": f"Blocked reserved Windows device name in zip: {info.filename}"}
            norm_key = member.rstrip("/").lower()
            if not info.is_dir():
                if norm_key in seen_members:
                    return {"error": f"Duplicate entry in zip archive: {info.filename}"}
                seen_members.add(norm_key)
            total_uncompressed += info.file_size
            if total_uncompressed > max_uncompressed:
                return {"error": f"ZIP uncompressed content exceeds {max_uncompressed_mb} MB limit"}
            if not info.is_dir():
                entries.append({"path": member, "size": info.file_size})

        uploads_root = (Path(root_dir) / "data" / "mcp_uploads" / proj_slug / f"{bundle_slug}_{sha8}").resolve()
        uploads_root.mkdir(parents=True, exist_ok=True)
        zip_dest = uploads_root / safe_name

        extracted_dir = uploads_root / "files"
        text_previews: list[str] = []
        preview_budget = 16000
        used_preview = 0

        if extract:
            import shutil as _shutil
            import tempfile as _tempfile
            extracted_root = extracted_dir.resolve()
            real_total = 0
            try:
                with _tempfile.TemporaryDirectory(dir=str(uploads_root)) as tmp_dir:
                    tmp_root = Path(tmp_dir).resolve()
                    staged_items: list[tuple[str, Path]] = []
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        member = info.filename.replace("\\", "/")
                        target_tmp = (tmp_root / member).resolve()
                        if not target_tmp.is_relative_to(tmp_root):
                            return {"error": f"Blocked path escape during extract: {info.filename}"}
                        target_tmp.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info, "r") as zsrc, open(target_tmp, "wb") as dst:
                            while True:
                                chunk = zsrc.read(65536)
                                if not chunk:
                                    break
                                real_total += len(chunk)
                                if real_total > max_uncompressed:
                                    return {"error": f"ZIP uncompressed content exceeds {max_uncompressed_mb} MB limit"}
                                dst.write(chunk)
                        staged_items.append((member, target_tmp))
                    zip_dest.write_bytes(raw_bytes)
                    extracted_dir.mkdir(parents=True, exist_ok=True)
                    for member, target_tmp in staged_items:
                        dest = (extracted_root / member).resolve()
                        if not dest.is_relative_to(extracted_root):
                            return {"error": f"Blocked path escape during extract: {member}"}
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        _shutil.move(str(target_tmp), str(dest))
                        if dest.suffix.lower() in _TEXT_EXTS and used_preview < preview_budget:
                            snippet = dest.read_bytes()[:4096].decode("utf-8", errors="replace").strip()
                            if snippet:
                                chunk_txt = f"### {member}\n{snippet[:1500]}"
                                text_previews.append(chunk_txt)
                                used_preview += len(chunk_txt)
            except Exception as exc:
                zip_dest.unlink(missing_ok=True)
                return {"error": f"Failed to extract ZIP archive safely: {exc}"}
        else:
            zip_dest.write_bytes(raw_bytes)

    now = _now_iso()
    chat_id = f"mcp-uploads-{proj_slug}"
    con.execute(
        "INSERT OR IGNORE INTO chats (id, source, title, started, updated, n_msgs, workspace, project_name) "
        "VALUES (?, 'mcp_upload', ?, ?, ?, 0, ?, ?)",
        (chat_id, f"MCP Uploads — {project_name or 'General'}", now, now, workspace, project_name),
    )

    canvas_id = f"zip-{bundle_slug}-{sha8}"
    disp_title = (title or Path(safe_name).stem).strip()
    manifest_lines = [
        f"# ZIP Upload: {disp_title}",
        f"- Archive: `{safe_name}` ({len(raw_bytes):,} bytes, {len(entries)} files)",
        f"- Project: {project_name or '(Unassigned)'}",
        f"- Stored at: `{zip_dest}`",
        "",
        "## Files",
    ]
    for e in entries[:100]:
        manifest_lines.append(f"- `{e['path']}` ({e['size']:,} B)")
    if len(entries) > 100:
        manifest_lines.append(f"- ...and {len(entries) - 100} more files")
    if text_previews:
        manifest_lines.extend(["", "## Indexed Text Previews", "", *text_previews])
    canvas_content = "\n".join(manifest_lines)

    norm_tags = _normalize_tags(tags)
    if norm_tags:
        _record_custom_subtags(root_dir, norm_tags)

    con.execute(
        "INSERT OR REPLACE INTO canvases "
        "(id, chat_id, title, content, type, file_path, workspace, updated, summary, tags_json, project_name, first_seen, summarized_at) "
        "VALUES (?, ?, ?, ?, 'zip_bundle', ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            canvas_id,
            chat_id,
            disp_title,
            canvas_content,
            str(zip_dest),
            workspace,
            now,
            (summary or "").strip(),
            json.dumps(norm_tags, ensure_ascii=False),
            (project_name or "").strip(),
            now,
            now if (summary or norm_tags) else "",
        ),
    )
    con.commit()

    return {
        "status": "uploaded",
        "canvas_id": canvas_id,
        "chat_id": chat_id,
        "title": disp_title,
        "project_name": project_name or "",
        "zip_path": str(zip_dest),
        "extracted_dir": str(extracted_dir) if extract else "",
        "file_count": len(entries),
        "zip_bytes": len(raw_bytes),
        "uncompressed_bytes": total_uncompressed,
        "files": [e["path"] for e in entries[:30]],
    }


# ─── Message-Level Verbatim Prompt Matching & Ask-Count Receipt ──────────────

_STOPWORDS = {
    "a", "an", "the", "to", "for", "of", "in", "on", "at", "is", "it", "be",
    "we", "i", "you", "my", "me", "and", "or", "with", "that", "this", "can",
    "do", "have", "get", "make", "add", "want", "need", "like", "just", "from",
}


def _tokenize(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9_]{2,}", (text or "").lower()) if t not in _STOPWORDS}


def _find_match_span_in_text(text: str, query: str, mode: str) -> tuple[int, int] | None:
    """Return (start, end) char span for the first match of query inside text, or None."""
    txt = text or ""
    q = (query or "").strip()
    if not txt or not q:
        return None
    q_low = q.lower()
    if mode == "exact":
        idx = txt.lower().find(q_low)
        return (idx, idx + len(q)) if idx >= 0 else None
    if mode == "regex":
        try:
            rx = re.compile(q, re.I)
            m = rx.search(txt)
            return (m.start(), m.end()) if m else None
        except re.error:
            idx = txt.lower().find(q_low)
            return (idx, idx + len(q)) if idx >= 0 else None
    # keyword mode: prefer literal phrase, else first matching query token
    idx = txt.lower().find(q_low)
    if idx >= 0:
        return (idx, idx + len(q))
    q_toks = _tokenize(q)
    for qt in q_toks:
        m = re.search(rf"\b{re.escape(qt)}\b", txt, re.I)
        if m:
            return (m.start(), m.end())
        i2 = txt.lower().find(qt.lower())
        if i2 >= 0:
            return (i2, i2 + len(qt))
    return None


def filter_matching_messages(
    messages: list[dict[str, Any]],
    query: str,
    match_mode: str = "keyword",
    min_score: float = 0.25,
    span: str = "turn",
    span_size: int | None = None,
) -> list[dict[str, Any]]:
    """Filter individual messages to only those matching a subject/feature query.

    Modes:
      - 'exact': case-insensitive substring match
      - 'regex': case-insensitive regex match
      - 'keyword': all non-stopword query tokens present (or substring match)
      - 'semantic': hybrid token-overlap + optional embedding cosine similarity if available

    Span zoom (for exact/regex/keyword):
      - 'turn' (default): full message text unchanged
      - 'word': slice ±span_size words around the match (default 12)
      - 'sentence': slice ±span_size sentences around the match (default 1)
    """
    q = (query or "").strip()
    if not q or not messages:
        return messages

    mode = (match_mode or "keyword").strip().lower()
    span_mode = (span or "turn").strip().lower()
    if span_mode not in ("turn", "word", "sentence"):
        span_mode = "turn"
    q_low = q.lower()
    q_toks = _tokenize(q)

    def _apply_span(m_item: dict[str, Any]) -> dict[str, Any]:
        if span_mode == "turn":
            return m_item
        txt = m_item.get("text") or ""
        bounds = _find_match_span_in_text(txt, q, mode)
        if bounds is None:
            return m_item
        from .self_dev import slice_match_span
        eff_sz = span_size
        if span_mode == "word":
            eff_sz = int(eff_sz) if (eff_sz is not None and int(eff_sz) > 0) else 12
        else:
            eff_sz = int(eff_sz) if (eff_sz is not None and int(eff_sz) >= 0) else 1
        sliced = slice_match_span(txt, bounds[0], bounds[1], zoom=span_mode, size=eff_sz)
        out_m = dict(m_item)
        out_m["text"] = sliced["snippet"]
        out_m["span"] = sliced["zoom"]
        out_m["span_size"] = sliced["span_size"]
        out_m["full_chars"] = sliced["full_chars"]
        out_m["truncated"] = sliced["truncated"]
        return out_m

    if mode == "exact":
        return [_apply_span(m) for m in messages if q_low in (m.get("text") or "").lower()]

    if mode == "regex":
        try:
            rx = re.compile(q, re.I)
        except re.error:
            return [_apply_span(m) for m in messages if q_low in (m.get("text") or "").lower()]
        return [_apply_span(m) for m in messages if rx.search(m.get("text") or "")]

    if mode == "keyword":
        out = []
        for m in messages:
            txt = (m.get("text") or "").lower()
            if q_low in txt:
                out.append(_apply_span(m))
                continue
            if q_toks:
                m_toks = _tokenize(txt)
                if q_toks.issubset(m_toks):
                    out.append(_apply_span(m))
        return out

    # Semantic mode: try local embedder if available, otherwise weighted lexical + stem overlap
    scored: list[tuple[float, dict[str, Any]]] = []
    q_vec = None
    m_vecs = None
    try:
        from . import embed as _embed
        if hasattr(_embed, "embed_texts"):
            vecs = _embed.embed_texts([q] + [m.get("text", "")[:1000] for m in messages])
            if vecs is not None and len(vecs) == len(messages) + 1:
                import numpy as np
                arr = np.asarray(vecs, dtype=np.float32)
                norms = np.linalg.norm(arr, axis=1, keepdims=True) + 1e-12
                arr = arr / norms
                q_vec = arr[0]
                m_vecs = arr[1:]
    except Exception:
        q_vec = None

    for i, m in enumerate(messages):
        txt = (m.get("text") or "").lower()
        lex_score = 0.0
        if q_low in txt:
            lex_score = 1.0
        elif q_toks:
            m_toks = _tokenize(txt)
            # Prefix/stem-tolerant overlap
            hits = sum(1 for qt in q_toks if qt in m_toks or any(mt.startswith(qt[:4]) for mt in m_toks if len(qt) >= 4))
            lex_score = hits / len(q_toks)

        sem_score = float(q_vec @ m_vecs[i]) if (q_vec is not None and m_vecs is not None) else 0.0
        score = max(lex_score, sem_score)
        if score >= min_score:
            m_copy = dict(m)
            m_copy["match_score"] = round(score, 3)
            scored.append((score, m_copy))

    return [m for _, m in scored]


def build_ask_count_receipt(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute exact ask-frequency statistics across matched verbatim prompts."""
    all_ts: list[str] = []
    per_chat: list[dict[str, Any]] = []
    total = 0
    for r in results:
        ch = r["chat"]
        msgs = r.get("messages") or []
        cnt = len(msgs)
        total += cnt
        chat_ts = [str(m.get("ts") or "") for m in msgs if m.get("ts")]
        fallback_ts = str(ch.get("started") or ch.get("updated") or "")
        if chat_ts:
            all_ts.extend(chat_ts)
        elif fallback_ts:
            all_ts.append(fallback_ts)
        per_chat.append({
            "chat_id": ch["id"],
            "title": ch.get("title") or ch["id"],
            "source": ch.get("source") or "",
            "matching_prompts": cnt,
            "date": (chat_ts[0] if chat_ts else fallback_ts),
        })

    all_ts_sorted = sorted(t for t in all_ts if t)
    return {
        "total_matching_prompts": total,
        "unique_chats": len(results),
        "first_asked": all_ts_sorted[0] if all_ts_sorted else "",
        "last_asked": all_ts_sorted[-1] if all_ts_sorted else "",
        "per_chat_counts": per_chat[:30],
    }


def flatten_tags_list(raw_tags: Any) -> list[str]:
    """Flatten stored tags_json (dict or list) into a deduplicated list of general display tag strings."""
    if not raw_tags:
        return []
    parsed = raw_tags
    if isinstance(raw_tags, str):
        try:
            parsed = json.loads(raw_tags)
        except Exception:
            return [p.strip() for p in raw_tags.split(",") if p.strip()]
    out: list[str] = []
    seen: set[str] = set()
    if isinstance(parsed, list):
        for x in parsed:
            s = str(x).strip()
            if s and s.lower() not in seen:
                seen.add(s.lower())
                out.append(s)
    elif isinstance(parsed, dict):
        for k, v in parsed.items():
            if isinstance(v, list) and v:
                for x in v:
                    s = str(x).strip()
                    if s and s.lower() not in seen:
                        seen.add(s.lower())
                        out.append(s)
            elif str(k).strip() and str(k).strip().lower() != "general":
                s = str(k).strip()
                if s.lower() not in seen:
                    seen.add(s.lower())
                    out.append(s)
    return out[:12]


def purge_gdrive_link_stubs(con: sqlite3.Connection) -> int:
    """Delete legacy gdrive_link stub canvases (and their orphaned stub files) so they never burn MCP tokens."""
    rows = con.execute(
        "SELECT id, file_path FROM canvases "
        "WHERE LOWER(COALESCE(type, '')) = 'gdrive_link' "
        "OR (id LIKE 'gdrive-%' AND content LIKE 'Google Workspace Artifact (%' AND LENGTH(content) < 450)"
    ).fetchall()
    if not rows:
        return 0
    for r in rows:
        fp = str(r["file_path"] or "").strip()
        if fp:
            try:
                p = Path(fp)
                if p.exists() and p.is_file() and p.stat().st_size < 600:
                    p.unlink(missing_ok=True)
            except Exception:
                pass
    con.execute(
        "DELETE FROM canvases "
        "WHERE LOWER(COALESCE(type, '')) = 'gdrive_link' "
        "OR (id LIKE 'gdrive-%' AND content LIKE 'Google Workspace Artifact (%' AND LENGTH(content) < 450)"
    )
    con.commit()
    return len(rows)


_GDRIVE_STUB_WHERE = (
    "LOWER(COALESCE(type, '')) = 'gdrive_link' "
    "OR (id LIKE 'gdrive-%' AND content LIKE 'Google Workspace Artifact (%' AND LENGTH(content) < 450)"
)

_GDRIVE_LOGIN_MARKERS = (
    "accounts.google.com/v3/signin",
    "accounts.google.com/ServiceLogin",
    "<title>Sign in - Google Accounts",
    "Google Docs: Sign-in",
    "Google Drive: Sign-in",
    "Sign in - Google Accounts",
)


def _is_google_login_html(text: str, content_type: str = "") -> bool:
    head = (text or "")[:2500]
    low = head.lower()
    if any(m.lower() in low for m in _GDRIVE_LOGIN_MARKERS):
        return True
    if "text/html" in (content_type or "").lower() and ("<form" in low and "servicelogin" in low or "gaia_loginform" in low):
        return True
    return False


def _parse_gdrive_stub(canvas_id: str, content: str) -> tuple[str, str, str]:
    """Extract (drive_id, kind, url) from a gdrive_link stub canvas."""
    drive_id = ""
    kind = "file"
    url = ""
    m_id = re.search(r"Drive ID:\s*([A-Za-z0-9_-]{10,})", content or "")
    if m_id:
        drive_id = m_id.group(1).strip()
    elif str(canvas_id or "").startswith("gdrive-"):
        drive_id = str(canvas_id)[7:].strip()

    m_kind = re.search(r"Google Workspace Artifact \(([^)]+)\)", content or "")
    if m_kind:
        kind = m_kind.group(1).strip().lower()

    m_url = re.search(r"URL:\s*(https?://\S+)", content or "")
    if m_url:
        url = m_url.group(1).strip()
        if not drive_id:
            m_u = re.search(r"/(?:document|spreadsheets|presentation|file)/d/([A-Za-z0-9_-]{10,})", url)
            if m_u:
                drive_id = m_u.group(1)
        if kind == "file":
            if "/document/d/" in url:
                kind = "document"
            elif "/spreadsheets/d/" in url:
                kind = "spreadsheets"
            elif "/presentation/d/" in url:
                kind = "presentation"
    return drive_id, kind, url


def list_rclone_gdrive_remotes() -> list[str]:
    """List all configured rclone remotes of type 'drive', with the primary configured remote first."""
    import subprocess
    import sys
    try:
        from .config import get_gdrive_config
        from .sync_setup_helper import resolve_tool
        gcfg = get_gdrive_config()
        primary = str(gcfg.get("rclone_remote") or "gdrive").strip().rstrip(":")
        rclone_bin = resolve_tool("rclone")
        if not rclone_bin:
            return []
        kwargs = {"capture_output": True, "text": True, "timeout": 15}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        dump = subprocess.run([rclone_bin, "config", "dump"], **kwargs)
        if dump.returncode != 0 or not dump.stdout.strip():
            return []
        cfg_map = json.loads(dump.stdout)
        drive_remotes = [
            name for name, sec in cfg_map.items()
            if isinstance(sec, dict) and str(sec.get("type") or "").strip().lower() == "drive"
        ]
        if primary in drive_remotes:
            drive_remotes.remove(primary)
            drive_remotes.insert(0, primary)
        return drive_remotes
    except Exception:
        return []


def _get_all_rclone_gdrive_tokens() -> list[tuple[str, str]]:
    """Refresh and collect (remote_name, access_token) pairs for ALL configured rclone Google Drive remotes."""
    import subprocess
    import sys
    try:
        from .sync_setup_helper import resolve_tool
        rclone_bin = resolve_tool("rclone")
        if not rclone_bin:
            return []
        remotes = list_rclone_gdrive_remotes()
        if not remotes:
            return []
        kwargs = {"capture_output": True, "text": True, "timeout": 15}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        # Refresh each drive remote's OAuth2 token quietly
        for rem in remotes:
            try:
                subprocess.run([rclone_bin, "about", f"{rem}:", "--json"], **kwargs)
            except Exception:
                pass
        dump = subprocess.run([rclone_bin, "config", "dump"], **kwargs)
        if dump.returncode != 0 or not dump.stdout.strip():
            return []
        cfg_map = json.loads(dump.stdout)
        out: list[tuple[str, str]] = []
        for rem in remotes:
            sec = cfg_map.get(rem) or {}
            tok_raw = sec.get("token")
            tok = ""
            if isinstance(tok_raw, str) and tok_raw.strip().startswith("{"):
                tok = str(json.loads(tok_raw).get("access_token") or "").strip()
            elif isinstance(tok_raw, dict):
                tok = str(tok_raw.get("access_token") or "").strip()
            if tok:
                out.append((rem, tok))
        return out
    except Exception:
        return []


def _get_rclone_gdrive_access_token() -> str:
    """Backwards-compatible helper returning the primary rclone Google Drive access_token."""
    toks = _get_all_rclone_gdrive_tokens()
    return toks[0][1] if toks else ""


def _http_fetch_text(url: str, headers: dict[str, str] | None = None, timeout: int = 25) -> tuple[int, str, str]:
    """Fetch URL returning (status_code, content_type, decoded_text)."""
    import urllib.error
    import urllib.request

    hdrs = {"User-Agent": "ChatContext/2.10.0"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = resp.headers.get("Content-Type", "")
            max_fetch_bytes = 20 * 1024 * 1024
            buf = bytearray()
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > max_fetch_bytes:
                    return 413, ctype, ""
            raw = bytes(buf)
            if "application/pdf" in ctype.lower() or raw[:4] == b"%PDF":
                try:
                    import io
                    from pypdf import PdfReader
                    reader = PdfReader(io.BytesIO(raw))
                    txt = "\n\n".join((pg.extract_text() or "") for pg in reader.pages).strip()
                    if txt:
                        return int(resp.status), "text/plain", txt
                except Exception:
                    pass
            return int(resp.status), ctype, raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return int(e.code), e.headers.get("Content-Type", "") if e.headers else "", ""
    except Exception:
        return 0, "", ""


def _infer_hydrated_type_and_ext(kind: str, title: str, content_type: str, text: str) -> tuple[str, str]:
    ct = (content_type or "").lower()
    low_t = (title or "").lower()
    if kind == "spreadsheets" or "text/csv" in ct or low_t.endswith(".csv"):
        return "csv", ".csv"
    if "text/html" in ct or low_t.endswith((".html", ".htm")) or text.lstrip().lower().startswith(("<!doctype html", "<html")):
        return "html", ".html"
    if "application/json" in ct or low_t.endswith(".json"):
        return "code", ".json"
    if low_t.endswith(".py"):
        return "code", ".py"
    if low_t.endswith((".js", ".ts", ".jsx", ".tsx")):
        return "code", Path(low_t).suffix
    return "markdown", ".md"


def _fetch_gdrive_artifact(
    drive_id: str,
    kind: str,
    access_token: str = "",
    access_tokens: list[tuple[str, str]] | None = None,
    fetcher=None,
) -> tuple[str, str, str, str, str]:
    """
    Fetch actual file contents for a Google Drive artifact across all linked rclone Drive accounts.
    Returns (status, content_text, content_type, resolved_name, matched_remote) where status is
    'ok' | 'requires_gdrive_auth' | 'not_found' | 'failed'.
    """
    do_fetch = fetcher or _http_fetch_text
    resolved_name = ""
    token_pairs: list[tuple[str, str]] = list(access_tokens or [])
    if access_token and not any(t == access_token for _, t in token_pairs):
        token_pairs.insert(0, ("gdrive", access_token))

    saw_auth_error = False
    saw_not_found = False

    # Try each linked Google Drive account's OAuth token in order until one returns HTTP 200
    for remote_name, tok in token_pairs:
        auth_h = {"Authorization": f"Bearer {tok}"}
        eff_kind = kind
        rem_resolved_name = ""
        if kind == "file":
            st_m, _, body_m = do_fetch(
                f"https://www.googleapis.com/drive/v3/files/{drive_id}?fields=name,mimeType",
                auth_h,
            )
            if st_m in (401, 403):
                saw_auth_error = True
                continue
            if st_m == 404:
                saw_not_found = True
                continue
            if st_m == 200 and body_m.strip().startswith("{"):
                try:
                    meta = json.loads(body_m)
                    rem_resolved_name = str(meta.get("name") or "").strip()
                    mt = str(meta.get("mimeType") or "")
                    if mt == "application/vnd.google-apps.document":
                        eff_kind = "document"
                    elif mt == "application/vnd.google-apps.spreadsheet":
                        eff_kind = "spreadsheets"
                    elif mt == "application/vnd.google-apps.presentation":
                        eff_kind = "presentation"
                except Exception:
                    pass

        rem_urls: list[str] = []
        if eff_kind == "document":
            rem_urls.append(f"https://www.googleapis.com/drive/v3/files/{drive_id}/export?mimeType=text/markdown")
            rem_urls.append(f"https://www.googleapis.com/drive/v3/files/{drive_id}/export?mimeType=text/plain")
        elif eff_kind == "spreadsheets":
            rem_urls.append(f"https://www.googleapis.com/drive/v3/files/{drive_id}/export?mimeType=text/csv")
        elif eff_kind == "presentation":
            rem_urls.append(f"https://www.googleapis.com/drive/v3/files/{drive_id}/export?mimeType=text/plain")
        else:
            rem_urls.append(f"https://www.googleapis.com/drive/v3/files/{drive_id}?alt=media")

        for url in rem_urls:
            st, ctype, text = do_fetch(url, auth_h)
            if st in (401, 403):
                saw_auth_error = True
                break
            if st == 404:
                saw_not_found = True
                break
            if st == 200 and text and text.strip():
                if _is_google_login_html(text, ctype):
                    saw_auth_error = True
                    break
                return "ok", text, ctype, (rem_resolved_name or resolved_name), remote_name

    # Public / link-shared export fallback
    pub_urls: list[str] = []
    if kind == "document":
        pub_urls.append(f"https://docs.google.com/document/d/{drive_id}/export?format=md")
        pub_urls.append(f"https://docs.google.com/document/d/{drive_id}/export?format=txt")
    elif kind == "spreadsheets":
        pub_urls.append(f"https://docs.google.com/spreadsheets/d/{drive_id}/export?format=csv")
    elif kind == "presentation":
        pub_urls.append(f"https://docs.google.com/presentation/d/{drive_id}/export?format=txt")
    else:
        pub_urls.append(f"https://drive.google.com/uc?export=download&id={drive_id}")

    for url in pub_urls:
        st, ctype, text = do_fetch(url, {})
        if st in (401, 403):
            saw_auth_error = True
            continue
        if st == 404:
            saw_not_found = True
            continue
        if st == 200 and text and text.strip():
            if _is_google_login_html(text, ctype):
                saw_auth_error = True
                continue
            return "ok", text, ctype, resolved_name, "public"

    if saw_auth_error:
        return "requires_gdrive_auth", "", "", resolved_name, ""
    if saw_not_found:
        return "not_found", "", "", resolved_name, ""
    return "failed", "", "", resolved_name, ""


def hydrate_gdrive_stubs(
    con: sqlite3.Connection,
    root_dir: Path,
    *,
    limit: int = 25,
    canvas_id: str = "",
    access_token: str | None = None,
    access_tokens: list[tuple[str, str]] | None = None,
    fetcher=None,
) -> dict[str, Any]:
    """
    Replace gdrive_link stub canvases in-place with the actual Google Drive file contents
    (Markdown for Docs, CSV for Sheets, text for Slides, raw text/code/PDF text for Drive files).
    Uses the configured rclone Google Drive OAuth token when available, with public-export fallback.
    """
    ensure_organize_columns(con)
    lim = max(1, min(200, int(limit or 25)))
    if canvas_id:
        rows = con.execute(
            f"SELECT id, chat_id, title, content, type, file_path, workspace FROM canvases "
            f"WHERE id = ? AND ({_GDRIVE_STUB_WHERE})",
            (canvas_id,),
        ).fetchall()
    else:
        rows = con.execute(
            f"SELECT id, chat_id, title, content, type, file_path, workspace FROM canvases "
            f"WHERE {_GDRIVE_STUB_WHERE} ORDER BY updated DESC LIMIT ?",
            (lim,),
        ).fetchall()

    if not rows:
        return {
            "ok": True,
            "total_stubs": 0,
            "hydrated": 0,
            "requires_auth": 0,
            "failed": 0,
            "rclone_authenticated": False,
            "items": [],
            "message": "No unhydrated Google Drive stub canvases found.",
        }

    if access_tokens is not None:
        tok_pairs = list(access_tokens)
    elif access_token is not None:
        tok_pairs = [("gdrive", str(access_token))] if str(access_token).strip() else []
    else:
        tok_pairs = _get_all_rclone_gdrive_tokens()
    remotes_checked = [r for r, _ in tok_pairs]
    hydrated = 0
    requires_auth = 0
    failed = 0
    results: list[dict[str, Any]] = []
    now_iso = _now_iso()

    for r in rows:
        cid = str(r["id"])
        chat_id = str(r["chat_id"] or "")
        title = str(r["title"] or cid)
        from .storage_codec import decompress_text
        content = decompress_text(r["content"] or "")
        old_fp = str(r["file_path"] or "").strip()

        drive_id, kind, _url = _parse_gdrive_stub(cid, content)
        if not drive_id:
            failed += 1
            results.append({"id": cid, "title": title, "status": "failed", "reason": "missing_drive_id"})
            continue

        st, body, ctype, resolved_name, matched_remote = _fetch_gdrive_artifact(drive_id, kind, access_tokens=tok_pairs, fetcher=fetcher)
        if st != "ok":
            if st == "requires_gdrive_auth":
                requires_auth += 1
            else:
                failed += 1
            results.append({"id": cid, "title": title, "drive_id": drive_id, "kind": kind, "status": st})
            continue

        new_title = title
        if resolved_name and (not title or title.lower().startswith("google ") or title == cid):
            new_title = resolved_name
        new_type, ext = _infer_hydrated_type_and_ext(kind, new_title, ctype, body)

        # Write real file to canvases/<chat_id>/ (or canvases/hydrated/)
        safe_chat = re.sub(r"[^A-Za-z0-9._-]+", "_", chat_id or "hydrated").strip("_") or "hydrated"
        safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", new_title).strip("_")[:80] or cid
        if safe_stem.lower().endswith(ext):
            fname = safe_stem
        else:
            fname = f"{safe_stem}{ext}"
        dest_dir = Path(root_dir) / "canvases" / safe_chat
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = dest_dir / fname
        dest_path.write_text(body, encoding="utf-8")

        # Remove old stub file if it was at a different path
        if old_fp and str(dest_path) != old_fp:
            try:
                old_p = Path(old_fp)
                if old_p.exists() and old_p.is_file() and old_p.stat().st_size < 600:
                    old_p.unlink(missing_ok=True)
            except Exception:
                pass

        con.execute(
            "UPDATE canvases SET title=?, content=?, type=?, file_path=?, updated=? WHERE id=?",
            (new_title, body, new_type, str(dest_path), now_iso, cid),
        )
        hydrated += 1
        results.append({
            "id": cid,
            "title": new_title,
            "drive_id": drive_id,
            "new_type": new_type,
            "chars": len(body),
            "file_path": str(dest_path),
            "hydrated_by_remote": matched_remote,
            "status": "hydrated",
        })

    if hydrated:
        con.commit()

    hint = ""
    if requires_auth > 0:
        if not tok_pairs:
            hint = (
                f"{requires_auth} private Drive stub(s) require Google Drive authentication. "
                "Add a Google Drive account via 'Export All -> Add Google Drive Account' (rclone) and click 'Hydrate Drive Stub Canvases' again."
            )
        else:
            hint = (
                f"{requires_auth} stub(s) could not be accessed by linked remote(s) ({', '.join(remotes_checked)}). "
                "If those files belong to another Google account, click 'Export All -> Add Google Drive Account' to link it and re-run hydration."
            )
    return {
        "ok": True,
        "total_stubs": len(rows),
        "hydrated": hydrated,
        "requires_auth": requires_auth,
        "failed": failed,
        "rclone_authenticated": bool(tok_pairs),
        "remotes_checked": remotes_checked,
        "items": results,
        "hint": hint,
        "message": (
            f"Hydrated {hydrated}/{len(rows)} Google Drive stub(s) with full file contents"
            + (f" across {len(remotes_checked)} Drive remote(s) ({', '.join(remotes_checked)})" if remotes_checked else "")
            + "."
            + (f" ({requires_auth} need another Google account linked via rclone)" if requires_auth else "")
        ),
    }
