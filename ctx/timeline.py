"""VFT Timeline & Achievements extractor from chats.sqlite."""
import json
import os
import re
import tempfile
import threading
import sqlite3
from collections import defaultdict
from .db import DB_PATH, connect
from .storage_codec import decompress_text

_CACHE_MEM = {"sig": None, "data": None}
_CACHE_LOCK = threading.Lock()
_CACHE_FILE = DB_PATH.parent / "vft_timeline_cache.json"
_REBUILD_LOCK = threading.Lock()
_REBUILDING = False


CONCEPT_DEFS = [
    ("vft", "Vector Field Theory (VFT)", "Concept", r"\b(?:vector field theory|vft)\b"),
    ("hegemony", "Psochic Hegemony", "Concept", r"\bpsochic\s+hegemony\b|\bhegemonic\s+audit\b"),
    ("actualism", "Actualism & AE-C", "Concept", r"\bactualism\b|\baction-effect\b"),
    ("7x7x7", "7x7x7 / 42-Structure", "Concept", r"\b7x7x7\b|\b42-structure\b|\bq-plane|\b343\s+(?:vector|kanon|matrix|node)"),
    ("aletheia", "Aletheia / Alethekanon", "System", r"\baletheia\b|\balethekanon\b|\bbrothekanon\b|\bawwthekanon\b"),
    ("kanon", "National Kanon (343)", "Framework", r"\bkanon\b|\bqqci\b"),
    ("irm", "Infinitesimal Reality Math (IRM)", "Math", r"\binfinitesimal reality math\b|\birm\b"),
    ("gluon", "Semantic Gluon / Modal Topology", "System", r"\bsemantic gluon\b|\bmodal topology\b|\b8-vertex\b"),
    ("nen", "National Energy / NEN", "Policy", r"\bnen\b|\bnational energy\b"),
    ("bsky", "Bluesky Factcheck Bot", "System", r"\bbluesky\b|\bbsky\b|\btrinary synthesis\b"),
    ("lean", "Lean 4 Formalizations", "Deliverable", r"\blean\s*4\b|\.lean\b"),
    ("paper", "Formal Papers & Treatises", "Deliverable", r"\bformal paper\b|\bcompendium\b|\btreatise\b"),
]

VFT_SQL_FILTER = """
(
  m.text LIKE '%vector field theory%'
  OR m.text LIKE '% vft%'
  OR m.text LIKE 'vft%'
  OR m.text LIKE '%psochic%'
  OR m.text LIKE '%actualism%'
  OR m.text LIKE '%alethekanon%'
  OR m.text LIKE '%aletheia%'
  OR m.text LIKE '%kanon%'
  OR m.text LIKE '%7x7x7%'
  OR m.text LIKE '%infinitesimal reality%'
  OR m.text LIKE '%semantic gluon%'
  OR m.text LIKE '%Created Gemini Canvas titled%'
)
"""

_VFT_BLOB_FILTER_RE = re.compile(
    r"vector field theory|(?:^|\s)vft|psochic|actualism|alethekanon|aletheia|kanon|7x7x7|infinitesimal reality|semantic gluon|created gemini canvas titled",
    re.I,
)


def _db_sig(con):
    r1 = con.execute("SELECT COUNT(*), COALESCE(MAX(updated), '') FROM chats").fetchone()
    r2 = con.execute("SELECT COUNT(*) FROM messages").fetchone()
    try:
        r3 = con.execute("SELECT COUNT(*) FROM canvases").fetchone()
        c_cnt = r3[0]
    except sqlite3.OperationalError:
        c_cnt = 0
    return f"{r1[0]}:{r1[1]}:{r2[0]}:{c_cnt}"


def _bg_rebuild_timeline():
    global _REBUILDING
    with _REBUILD_LOCK:
        if _REBUILDING:
            return
        _REBUILDING = True
    try:
        con = connect()
        try:
            build_vft_timeline(con, force_refresh=True)
        finally:
            con.close()
    except Exception:
        pass
    finally:
        with _REBUILD_LOCK:
            _REBUILDING = False


def build_vft_timeline(con, force_refresh: bool = False):
    """Extract chronological VFT milestones, concept emergences, canvases, and monthly stats."""
    sig = _db_sig(con)
    if not force_refresh:
        with _CACHE_LOCK:
            mem_data = _CACHE_MEM["data"]
            mem_sig = _CACHE_MEM["sig"]
        if mem_data is not None:
            if mem_sig != sig:
                threading.Thread(target=_bg_rebuild_timeline, daemon=True).start()
            return mem_data
        if _CACHE_FILE.exists():
            try:
                cached = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
                if "data" in cached:
                    with _CACHE_LOCK:
                        _CACHE_MEM["sig"] = cached.get("sig")
                        _CACHE_MEM["data"] = cached["data"]
                    if cached.get("sig") != sig:
                        threading.Thread(target=_bg_rebuild_timeline, daemon=True).start()
                    return cached["data"]
            except Exception:
                pass
    plain_rows = con.execute(
        f"""
        SELECT m.chat_id, m.idx, m.role, m.ts, m.text, c.title, c.source, c.started, c.updated, c.url
        FROM messages m
        JOIN chats c ON c.id = m.chat_id
        WHERE typeof(m.text) = 'text' AND {VFT_SQL_FILTER}
        ORDER BY COALESCE(m.ts, c.started, '') ASC, m.idx ASC
        """
    ).fetchall()
    rows = [dict(r) for r in plain_rows]
    has_blobs = con.execute("SELECT 1 FROM messages WHERE typeof(text) = 'blob' LIMIT 1").fetchone()
    if has_blobs:
        blob_cur = con.execute(
            """
            SELECT m.chat_id, m.idx, m.role, m.ts, m.text, c.title, c.source, c.started, c.updated, c.url
            FROM messages m
            JOIN chats c ON c.id = m.chat_id
            WHERE typeof(m.text) = 'blob'
            ORDER BY COALESCE(m.ts, c.started, '') ASC, m.idx ASC
            """
        )
        for r in blob_cur:
            txt_dec = decompress_text(r["text"])
            if _VFT_BLOB_FILTER_RE.search(txt_dec):
                d = dict(r)
                d["text"] = txt_dec
                rows.append(d)
        rows.sort(key=lambda r: ((r["ts"] or r["started"] or ""), r["idx"] or 0))

    vft_chat_ids = set()
    monthly = defaultdict(lambda: {"messages": 0, "chats": set(), "deliverables": 0})
    concept_first = {}
    concept_counts = defaultdict(int)
    deliverables = []
    seen_deliverable_keys = set()

    compiled_concepts = [
        (key, label, cat, re.compile(pat, re.I))
        for key, label, cat, pat in CONCEPT_DEFS
    ]

    # Include canvases stored in the canvases table FIRST so message regex never double-counts them
    try:
        canvas_rows = con.execute(
            """
            SELECT cv.id, cv.chat_id, cv.title, cv.type AS kind, cv.updated AS created, c.title AS chat_title, c.source, c.url
            FROM canvases cv
            JOIN chats c ON c.id = cv.chat_id
            ORDER BY COALESCE(cv.updated, c.started, '') ASC
            """
        ).fetchall()
    except sqlite3.OperationalError:
        canvas_rows = []
    for cv in canvas_rows:
        ts = (cv["created"] or "")[:19]
        month = ts[:7] if len(ts) >= 7 and ts[:2] == "20" else ""
        ctitle = (cv["title"] or "Untitled Canvas").strip()
        dkey = (cv["chat_id"], ctitle.lower()[:60])
        if month and dkey not in seen_deliverable_keys:
            seen_deliverable_keys.add(dkey)
            monthly[month]["deliverables"] += 1
            deliverables.append({
                "id": f"db-canvas-{cv['id']}",
                "date": ts[:10],
                "ts": ts,
                "month": month,
                "category": "Deliverable",
                "title": f"{(cv['kind'] or 'Canvas').title()}: {ctitle}",
                "summary": f"Captured artifact in \"{cv['chat_title']}\"",
                "chat_id": cv["chat_id"],
                "chat_title": cv["chat_title"],
                "source": cv["source"],
                "url": cv["url"] or "",
            })

    for r in rows:
        chat_id = r["chat_id"]
        ts = (r["ts"] or r["started"] or "")[:19]
        month = ts[:7] if len(ts) >= 7 and ts[:2] == "20" else "unknown"
        txt = decompress_text(r["text"])
        title = r["title"] or chat_id

        vft_chat_ids.add(chat_id)
        if month != "unknown":
            monthly[month]["messages"] += 1
            monthly[month]["chats"].add(chat_id)

        # Track first emergence & total mentions of each concept
        for key, label, cat, rx in compiled_concepts:
            if rx.search(txt):
                concept_counts[key] += 1
                if key not in concept_first and month != "unknown":
                    snippet = " ".join(txt.strip().split())[:220]
                    concept_first[key] = {
                        "id": f"concept-{key}",
                        "date": ts[:10],
                        "ts": ts,
                        "month": month,
                        "category": cat,
                        "title": f"First Emergence: {label}",
                        "summary": snippet,
                        "chat_id": chat_id,
                        "chat_title": title,
                        "source": r["source"],
                        "url": r["url"] or "",
                    }

        # Track Created Gemini Canvas deliverables only when chat has no DB canvases
        if True:
            for m_canv in re.finditer(r"Created Gemini Canvas titled[\s\xa0]+([^\n\r#]{3,110})", txt):
                ctitle = re.sub(r"\s+", " ", m_canv.group(1)).strip(" *#:-")
                dkey = (chat_id, ctitle.lower()[:60])
                if dkey not in seen_deliverable_keys and month != "unknown":
                    seen_deliverable_keys.add(dkey)
                    monthly[month]["deliverables"] += 1
                    deliverables.append({
                        "id": f"canvas-{len(deliverables)}",
                        "date": ts[:10],
                        "ts": ts,
                        "month": month,
                        "category": "Deliverable",
                        "title": f"Canvas: {ctitle}",
                        "summary": f"Created in chat \"{title}\"",
                        "chat_id": chat_id,
                        "chat_title": title,
                        "source": r["source"],
                        "url": r["url"] or "",
                    })

    monthly_list = [
        {
            "month": m,
            "messages": d["messages"],
            "chats": len(d["chats"]),
            "deliverables": d["deliverables"],
        }
        for m, d in sorted(monthly.items())
    ]

    concepts_summary = [
        {
            "key": key,
            "label": label,
            "category": cat,
            "count": concept_counts[key],
            "first_date": concept_first[key]["date"] if key in concept_first else None,
        }
        for key, label, cat, _ in CONCEPT_DEFS
        if concept_counts[key] > 0
    ]

    events = sorted(
        list(concept_first.values()) + deliverables,
        key=lambda e: (e["ts"] or e["date"], e["title"]),
    )

    peak_month = max(monthly_list, key=lambda x: x["messages"]) if monthly_list else None
    dates = [e["date"] for e in events if e.get("date")]
    result = {
        "summary": {
            "vft_chats": len(vft_chat_ids),
            "vft_messages": len(rows),
            "deliverables": len(deliverables),
            "concepts_tracked": len(concepts_summary),
            "earliest_date": min(dates) if dates else "",
            "latest_date": max(dates) if dates else "",
            "peak_month": peak_month["month"] if peak_month else "",
            "peak_messages": peak_month["messages"] if peak_month else 0,
        },
        "monthly": monthly_list,
        "concepts": concepts_summary,
        "events": events,
    }
    with _CACHE_LOCK:
        _CACHE_MEM["sig"] = sig
        _CACHE_MEM["data"] = result
    try:
        _CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(_CACHE_FILE.parent), prefix=".vft_cache_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                fp.write(json.dumps({"sig": sig, "data": result}))
                fp.flush()
                os.fsync(fp.fileno())
            os.replace(tmp_name, _CACHE_FILE)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
    except Exception:
        pass
    return result


def warm_timeline_async():
    """Pre-warm the VFT timeline cache in a background daemon thread."""
    threading.Thread(target=_bg_rebuild_timeline, daemon=True).start()
