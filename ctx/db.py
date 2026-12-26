from functools import lru_cache
import json
import os
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .storage_codec import TEXT_ZLIB_MAGIC, decompress_text

_WAL_READY_LOCK = threading.Lock()
_WAL_READY_PATHS: set[tuple[str, int, int]] = set()


def _ensure_wal_once(con: sqlite3.Connection, target_db: Path) -> None:
    """Run PRAGMA journal_mode = WAL once per DB file inode+ctime instead of on every request."""
    try:
        st = target_db.stat()
        key: tuple[str, int, int] | None = (str(target_db.resolve()), int(st.st_ino), int(st.st_ctime_ns))
    except OSError:
        key = None
    if key is not None:
        with _WAL_READY_LOCK:
            if key in _WAL_READY_PATHS:
                return
    con.execute("PRAGMA journal_mode = WAL")
    try:
        st2 = target_db.stat()
        key2 = (str(target_db.resolve()), int(st2.st_ino), int(st2.st_ctime_ns))
        with _WAL_READY_LOCK:
            _WAL_READY_PATHS.add(key2)
    except OSError:
        pass

ROOT = Path(__file__).resolve().parent.parent


def get_data_root() -> Path:
    """Return writable runtime data directory (env override > ~/.chat_context when installed in site-packages > repo ROOT)."""
    env_dir = (os.environ.get("CHAT_CONTEXT_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    parts_low = {p.lower() for p in ROOT.parts}
    if "site-packages" in parts_low or "dist-packages" in parts_low:
        return (Path.home() / ".chat_context").resolve()
    return ROOT


DATA_ROOT = get_data_root()
DB_PATH = DATA_ROOT / "data" / "chats.sqlite"

CANVASES_DIR = DATA_ROOT / "canvases"
DRAFTS_DIR = DATA_ROOT / "drafts"
WORKSPACES_DIR = DATA_ROOT / "workspaces"

FTS_TOKENIZER = "porter unicode61 remove_diacritics 1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    user_named INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    title TEXT,
    started TEXT,
    updated TEXT,
    n_msgs INTEGER DEFAULT 0,
    src_mtime REAL DEFAULT 0,
    topic_id INTEGER REFERENCES topics(id),
    topic_locked INTEGER DEFAULT 0,
    emb BLOB,
    workspace TEXT DEFAULT 'default'
);
CREATE TABLE IF NOT EXISTS messages (
    chat_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    role TEXT NOT NULL,
    ts TEXT,
    text TEXT NOT NULL,
    PRIMARY KEY (chat_id, idx)
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    text TEXT NOT NULL,
    emb BLOB
);
CREATE INDEX IF NOT EXISTS idx_chunks_chat_idx ON chunks(chat_id, idx);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text,
    chat_id UNINDEXED,
    content='chunks',
    content_rowid='id',
    tokenize="porter unicode61 remove_diacritics 1"
);

CREATE TABLE IF NOT EXISTS term_aliases (
    acronym TEXT PRIMARY KEY,
    expansion TEXT NOT NULL,
    source_chat_id TEXT,
    updated_at REAL
);

CREATE TABLE IF NOT EXISTS memory_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    tags TEXT DEFAULT '',
    category TEXT DEFAULT 'general',
    entity_key TEXT DEFAULT '',
    status TEXT DEFAULT 'active',
    superseded_by INTEGER REFERENCES memory_notes(id),
    valid_from TEXT,
    valid_to TEXT,
    expires_at TEXT,
    workspace TEXT DEFAULT 'default',
    created TEXT NOT NULL,
    updated TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS canvases (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    type TEXT,
    file_path TEXT,
    workspace TEXT DEFAULT 'default',
    updated TEXT NOT NULL,
    FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_canvases_updated ON canvases(updated DESC);
CREATE INDEX IF NOT EXISTS idx_canvases_chat ON canvases(chat_id);
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    site TEXT NOT NULL,
    url TEXT NOT NULL,
    page_title TEXT,
    context_title TEXT,
    text TEXT NOT NULL,
    char_count INTEGER,
    word_count INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    file_path TEXT
);
CREATE INDEX IF NOT EXISTS idx_drafts_site ON drafts(site);
CREATE INDEX IF NOT EXISTS idx_drafts_updated ON drafts(updated_at DESC);

CREATE TABLE IF NOT EXISTS censored_chats (
    chat_id TEXT PRIMARY KEY,
    url TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_censored_url ON censored_chats(url);

CREATE TABLE IF NOT EXISTS scribe_entries (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL,
    site TEXT,
    url TEXT,
    title TEXT,
    text TEXT,
    status TEXT DEFAULT 'draft',
    updated TEXT
);
"""

V170_GRAPH_AND_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS memory_notes_fts USING fts5(
    title,
    content,
    tags,
    content='memory_notes',
    content_rowid='id',
    tokenize="porter unicode61 remove_diacritics 1"
);

CREATE TRIGGER IF NOT EXISTS memory_notes_ai AFTER INSERT ON memory_notes BEGIN
    INSERT INTO memory_notes_fts(rowid, title, content, tags)
    VALUES (new.id, new.title, new.content, new.tags);
END;

CREATE TRIGGER IF NOT EXISTS memory_notes_ad AFTER DELETE ON memory_notes BEGIN
    INSERT INTO memory_notes_fts(memory_notes_fts, rowid, title, content, tags)
    VALUES ('delete', old.id, old.title, old.content, old.tags);
END;

CREATE TRIGGER IF NOT EXISTS memory_notes_au AFTER UPDATE ON memory_notes BEGIN
    INSERT INTO memory_notes_fts(memory_notes_fts, rowid, title, content, tags)
    VALUES ('delete', old.id, old.title, old.content, old.tags);
    INSERT INTO memory_notes_fts(rowid, title, content, tags)
    VALUES (new.id, new.title, new.content, new.tags);
END;

CREATE TABLE IF NOT EXISTS kg_nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    node_type TEXT NOT NULL,
    ref_id TEXT NOT NULL,
    label TEXT NOT NULL,
    access_count INTEGER DEFAULT 0,
    last_accessed TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(node_type, ref_id)
);
CREATE INDEX IF NOT EXISTS idx_kg_nodes_ref ON kg_nodes(ref_id);

CREATE TABLE IF NOT EXISTS kg_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    src_id INTEGER NOT NULL REFERENCES kg_nodes(id) ON DELETE CASCADE,
    dst_id INTEGER NOT NULL REFERENCES kg_nodes(id) ON DELETE CASCADE,
    rel_type TEXT NOT NULL,
    base_weight REAL DEFAULT 1.0,
    hebbian_weight REAL DEFAULT 0.0,
    co_retrieval_count INTEGER DEFAULT 0,
    last_fired_at TEXT,
    valid_from TEXT DEFAULT '',
    valid_to TEXT,
    expired_at TEXT,
    created_at TEXT NOT NULL,
    provenance_chat_id TEXT,
    provenance_msg_idx INTEGER,
    UNIQUE(src_id, dst_id, rel_type, valid_from)
);
CREATE INDEX IF NOT EXISTS idx_kg_edges_src ON kg_edges(src_id, valid_from, valid_to);
CREATE INDEX IF NOT EXISTS idx_kg_edges_dst ON kg_edges(dst_id, valid_from, valid_to);

CREATE TABLE IF NOT EXISTS notebook_sources (
    id TEXT PRIMARY KEY,
    notebook_id TEXT NOT NULL,
    title TEXT NOT NULL,
    source_type TEXT DEFAULT '',
    url TEXT DEFAULT '',
    is_checked INTEGER DEFAULT 1,
    matched_canvas_id TEXT DEFAULT '',
    matched_chat_id TEXT DEFAULT '',
    match_score REAL DEFAULT 0.0,
    updated TEXT NOT NULL,
    FOREIGN KEY (notebook_id) REFERENCES chats(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_nb_sources_nb ON notebook_sources(notebook_id);
CREATE INDEX IF NOT EXISTS idx_nb_sources_chat ON notebook_sources(matched_chat_id);
CREATE INDEX IF NOT EXISTS idx_nb_sources_canvas ON notebook_sources(matched_canvas_id);

CREATE TABLE IF NOT EXISTS notebook_studio_items (
    id TEXT PRIMARY KEY,
    notebook_id TEXT NOT NULL,
    title TEXT NOT NULL,
    media_type TEXT DEFAULT '',
    duration TEXT DEFAULT '',
    source_count INTEGER DEFAULT 0,
    age_label TEXT DEFAULT '',
    media_url TEXT DEFAULT '',
    transcript TEXT DEFAULT '',
    correlated_sources_json TEXT DEFAULT '[]',
    updated TEXT NOT NULL,
    FOREIGN KEY (notebook_id) REFERENCES chats(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_nb_studio_nb ON notebook_studio_items(notebook_id);

CREATE TABLE IF NOT EXISTS triage_state (
    item_key TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'active',
    snooze_until TEXT DEFAULT '',
    updated TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_triage_state ON triage_state(state);

CREATE VIRTUAL TABLE IF NOT EXISTS canvases_fts USING fts5(
    title,
    content,
    chat_id UNINDEXED,
    content='canvases',
    content_rowid='rowid',
    tokenize="porter unicode61 remove_diacritics 1"
);

CREATE TRIGGER IF NOT EXISTS canvases_ai AFTER INSERT ON canvases BEGIN
    INSERT INTO canvases_fts(rowid, title, content, chat_id)
    VALUES (new.rowid, new.title, new.content, new.chat_id);
END;

CREATE TRIGGER IF NOT EXISTS canvases_ad AFTER DELETE ON canvases BEGIN
    INSERT INTO canvases_fts(canvases_fts, rowid, title, content, chat_id)
    VALUES ('delete', old.rowid, old.title, old.content, old.chat_id);
END;

CREATE TRIGGER IF NOT EXISTS canvases_au AFTER UPDATE ON canvases BEGIN
    INSERT INTO canvases_fts(canvases_fts, rowid, title, content, chat_id)
    VALUES ('delete', old.rowid, old.title, old.content, old.chat_id);
    INSERT INTO canvases_fts(rowid, title, content, chat_id)
    VALUES (new.rowid, new.title, new.content, new.chat_id);
END;
"""


def _exec_ddl_statements(con: sqlite3.Connection, sql_script: str) -> None:
    """Execute multi-statement DDL scripts via individual con.execute() calls without implicit commits."""
    buf = ""
    for line in sql_script.splitlines(keepends=True):
        buf += line
        if buf.strip() and sqlite3.complete_statement(buf):
            stmt = buf.strip()
            if stmt:
                con.execute(stmt)
            buf = ""
    if buf.strip():
        con.execute(buf.strip())


def find_table_schema(con: sqlite3.Connection, name: str) -> str | None:
    """Return the SQLite schema ('main', 'canvases_db', 'temp', ...) containing table/view `name`, or None."""
    try:
        db_rows = con.execute("PRAGMA database_list").fetchall()
    except sqlite3.Error:
        db_rows = [(0, "main", "")]
    for row in db_rows:
        schema = str(row[1])
        master = "sqlite_temp_master" if schema == "temp" else f'"{schema}".sqlite_master'
        try:
            hit = con.execute(
                f"SELECT 1 FROM {master} WHERE type IN ('table', 'view') AND name = ?",
                (name,),
            ).fetchone()
            if hit is not None:
                return schema
        except sqlite3.Error:
            continue
    return None


def table_exists_any(con: sqlite3.Connection, name: str) -> bool:
    """Return True if table/view `name` exists in main, temp, or any ATTACHed database."""
    return find_table_schema(con, name) is not None


def _fts_indexed_count(con: sqlite3.Connection, fts_table: str) -> int:
    """Return actual number of indexed documents in an external-content FTS5 table.

    Querying `SELECT count(*) FROM <fts_table>` on an external-content FTS5 table
    reads the backing content table rather than the FTS5 index, so `_docsize` must
    be inspected instead.
    """
    docsize = f"{fts_table}_docsize"
    ds_schema = find_table_schema(con, docsize)
    if ds_schema:
        return int(con.execute(f'SELECT count(*) FROM "{ds_schema}"."{docsize}"').fetchone()[0])
    return int(con.execute(f'SELECT count(*) FROM "{fts_table}"').fetchone()[0])


def _rebuild_chunks_fts(con: sqlite3.Connection) -> None:
    """Rebuild `chunks_fts`, reconstructing span-deduplicated chunks so FTS5 isn't wiped."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(chunks)")}
    has_spans = {"m_start", "c_start", "m_end", "c_end"}.issubset(cols)
    has_deduped = False
    if has_spans:
        has_deduped = (
            con.execute(
                "SELECT 1 FROM chunks "
                "WHERE (text IS NULL OR text = '') AND m_start IS NOT NULL "
                "LIMIT 1"
            ).fetchone()
            is not None
        )

    has_blob_text = (
        con.execute(
            "SELECT 1 FROM chunks WHERE typeof(text) = 'blob' LIMIT 1"
        ).fetchone()
        is not None
    )

    if not has_deduped and not has_blob_text:
        con.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')")
        return

    from .storage_codec import reconstruct_chunks

    con.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('delete-all')")
    last_id = -1
    while True:
        rows = con.execute(
            "SELECT id, chat_id FROM chunks WHERE id > ? ORDER BY id LIMIT 1000",
            (last_id,),
        ).fetchall()
        if not rows:
            break
        batch_ids = [int(r[0]) for r in rows]
        last_id = batch_ids[-1]
        texts = reconstruct_chunks(con, batch_ids)
        con.executemany(
            "INSERT INTO chunks_fts(rowid, text, chat_id) VALUES(?, ?, ?)",
            [(int(r[0]), texts.get(int(r[0]), ""), r[1]) for r in rows],
        )


def repair_chunks_fts(con: sqlite3.Connection) -> None:
    """Drop, recreate, and rebuild chunks_fts cleanly under CHATS_WRITE_LOCK."""
    with CHATS_WRITE_LOCK:
        con.execute("DROP TRIGGER IF EXISTS chunks_ai")
        con.execute("DROP TRIGGER IF EXISTS chunks_ad")
        con.execute("DROP TRIGGER IF EXISTS chunks_au")
        con.execute("DROP TABLE IF EXISTS chunks_fts")
        con.execute(
            """
            CREATE VIRTUAL TABLE chunks_fts USING fts5(
                text,
                chat_id UNINDEXED,
                content='chunks',
                content_rowid='id',
                tokenize="porter unicode61 remove_diacritics 1"
            )
            """
        )
        _rebuild_chunks_fts(con)
        con.commit()


def migrate_fts_tokenizers(con: sqlite3.Connection) -> dict[str, bool]:
    """Safely migrate legacy FTS5 tables using `tokenchars` (or missing porter) to `porter unicode61 remove_diacritics 1`.

    Rebuilds each affected FTS5 virtual table cleanly from its external content table without losing data.
    """
    migrated: dict[str, bool] = {}

    def _needs_migration(table_name: str) -> bool:
        row = con.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
        if not row or not row[0]:
            return False
        sql_low = str(row[0]).lower()
        return ("tokenchars" in sql_low) or ("porter unicode61" not in sql_low)

    # 1. chunks_fts (content='chunks', content_rowid='id')
    if _needs_migration("chunks_fts"):
        try:
            con.execute("DROP TRIGGER IF EXISTS chunks_ai")
            con.execute("DROP TRIGGER IF EXISTS chunks_ad")
            con.execute("DROP TRIGGER IF EXISTS chunks_au")
            con.execute("DROP TABLE IF EXISTS chunks_fts")
            con.execute(
                """
                CREATE VIRTUAL TABLE chunks_fts USING fts5(
                    text,
                    chat_id UNINDEXED,
                    content='chunks',
                    content_rowid='id',
                    tokenize="porter unicode61 remove_diacritics 1"
                )
                """
            )
            _rebuild_chunks_fts(con)
            con.commit()
            migrated["chunks_fts"] = True
        except Exception as e:
            if con.in_transaction:
                con.rollback()
            print(f"[db] chunks_fts tokenizer migration notice: {e}")
            migrated["chunks_fts"] = False

    # 2. canvases_fts (content='canvases', content_rowid='rowid')
    if _needs_migration("canvases_fts"):
        try:
            con.execute("DROP TRIGGER IF EXISTS canvases_ai")
            con.execute("DROP TRIGGER IF EXISTS canvases_ad")
            con.execute("DROP TRIGGER IF EXISTS canvases_au")
            con.execute("DROP TABLE IF EXISTS canvases_fts")
            con.execute(
                """
                CREATE VIRTUAL TABLE canvases_fts USING fts5(
                    title,
                    content,
                    chat_id UNINDEXED,
                    content='canvases',
                    content_rowid='rowid',
                    tokenize="porter unicode61 remove_diacritics 1"
                )
                """
            )
            con.execute(
                """
                CREATE TRIGGER canvases_ai AFTER INSERT ON canvases BEGIN
                    INSERT INTO canvases_fts(rowid, title, content, chat_id)
                    VALUES (new.rowid, new.title, new.content, new.chat_id);
                END
                """
            )
            con.execute(
                """
                CREATE TRIGGER canvases_ad AFTER DELETE ON canvases BEGIN
                    INSERT INTO canvases_fts(canvases_fts, rowid, title, content, chat_id)
                    VALUES ('delete', old.rowid, old.title, old.content, old.chat_id);
                END
                """
            )
            con.execute(
                """
                CREATE TRIGGER canvases_au AFTER UPDATE ON canvases BEGIN
                    INSERT INTO canvases_fts(canvases_fts, rowid, title, content, chat_id)
                    VALUES ('delete', old.rowid, old.title, old.content, old.chat_id);
                    INSERT INTO canvases_fts(rowid, title, content, chat_id)
                    VALUES (new.rowid, new.title, new.content, new.chat_id);
                END
                """
            )
            con.execute("INSERT INTO canvases_fts(canvases_fts) VALUES('rebuild')")
            con.commit()
            migrated["canvases_fts"] = True
        except Exception as e:
            if con.in_transaction:
                con.rollback()
            print(f"[db] canvases_fts tokenizer migration notice: {e}")
            migrated["canvases_fts"] = False

    # 3. memory_notes_fts (content='memory_notes', content_rowid='id')
    if _needs_migration("memory_notes_fts"):
        try:
            con.execute("DROP TRIGGER IF EXISTS memory_notes_ai")
            con.execute("DROP TRIGGER IF EXISTS memory_notes_ad")
            con.execute("DROP TRIGGER IF EXISTS memory_notes_au")
            con.execute("DROP TABLE IF EXISTS memory_notes_fts")
            con.execute(
                """
                CREATE VIRTUAL TABLE memory_notes_fts USING fts5(
                    title,
                    content,
                    tags,
                    content='memory_notes',
                    content_rowid='id',
                    tokenize="porter unicode61 remove_diacritics 1"
                )
                """
            )
            con.execute(
                """
                CREATE TRIGGER memory_notes_ai AFTER INSERT ON memory_notes BEGIN
                    INSERT INTO memory_notes_fts(rowid, title, content, tags)
                    VALUES (new.id, new.title, new.content, new.tags);
                END
                """
            )
            con.execute(
                """
                CREATE TRIGGER memory_notes_ad AFTER DELETE ON memory_notes BEGIN
                    INSERT INTO memory_notes_fts(memory_notes_fts, rowid, title, content, tags)
                    VALUES ('delete', old.id, old.title, old.content, old.tags);
                END
                """
            )
            con.execute(
                """
                CREATE TRIGGER memory_notes_au AFTER UPDATE ON memory_notes BEGIN
                    INSERT INTO memory_notes_fts(memory_notes_fts, rowid, title, content, tags)
                    VALUES ('delete', old.id, old.title, old.content, old.tags);
                    INSERT INTO memory_notes_fts(rowid, title, content, tags)
                    VALUES (new.id, new.title, new.content, new.tags);
                END
                """
            )
            con.execute("INSERT INTO memory_notes_fts(memory_notes_fts) VALUES('rebuild')")
            con.commit()
            migrated["memory_notes_fts"] = True
        except Exception as e:
            if con.in_transaction:
                con.rollback()
            print(f"[db] memory_notes_fts tokenizer migration notice: {e}")
            migrated["memory_notes_fts"] = False

    return migrated


def apply_v170_schema(con: sqlite3.Connection) -> None:
    """Apply v1.7.0 workspace columns, memory_notes_fts, and bi-temporal knowledge graph tables."""
    has_main_canvases = bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='canvases'").fetchone())
    tbls = ("chats", "canvases", "memory_notes") if has_main_canvases else ("chats", "memory_notes")
    for tbl in tbls:
        cols = {r[1] for r in con.execute(f"PRAGMA table_info({tbl})")}
        if "workspace" not in cols:
            con.execute(f"ALTER TABLE {tbl} ADD COLUMN workspace TEXT DEFAULT 'default'")
            con.execute(f"UPDATE {tbl} SET workspace = 'default' WHERE workspace IS NULL OR workspace = ''")

    con.execute("CREATE INDEX IF NOT EXISTS idx_chats_workspace ON chats(workspace, updated DESC)")
    if has_main_canvases:
        con.execute("CREATE INDEX IF NOT EXISTS idx_canvases_workspace ON canvases(workspace, updated DESC)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_memory_notes_workspace ON memory_notes(workspace, status, updated DESC)")

    if has_main_canvases:
        _exec_ddl_statements(con, V170_GRAPH_AND_FTS_SCHEMA)
    else:
        filtered_v170 = V170_GRAPH_AND_FTS_SCHEMA.split("CREATE VIRTUAL TABLE IF NOT EXISTS canvases_fts")[0]
        _exec_ddl_statements(con, filtered_v170)

    try:
        notes_cnt = con.execute("SELECT count(*) FROM memory_notes").fetchone()[0]
        fts_cnt = _fts_indexed_count(con, "memory_notes_fts")
        if notes_cnt > 0 and fts_cnt == 0:
            con.execute("INSERT INTO memory_notes_fts(memory_notes_fts) VALUES('rebuild')")
    except Exception as e:
        print(f"[db] memory_notes_fts check notice: {e}")

    try:
        cv_cnt = con.execute("SELECT count(*) FROM canvases").fetchone()[0]
        cv_fts_cnt = _fts_indexed_count(con, "canvases_fts")
        if cv_cnt > 0 and cv_fts_cnt == 0:
            con.execute("INSERT INTO canvases_fts(canvases_fts) VALUES('rebuild')")
    except Exception as e:
        print(f"[db] canvases_fts check notice: {e}")

    con.commit()



V230_SCHEMA = """
CREATE TABLE IF NOT EXISTS chunk_embeddings (
    chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    emb BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS topic_tree_nodes (
    node_id TEXT PRIMARY KEY,
    parent_id TEXT,
    depth INTEGER NOT NULL,
    label TEXT DEFAULT '',
    item_count INTEGER DEFAULT 0,
    is_leaf INTEGER DEFAULT 1,
    center_blob BLOB,
    child_protos_blob BLOB
);

CREATE TABLE IF NOT EXISTS topic_tree_membership (
    chat_id TEXT PRIMARY KEY,
    leaf_node_id TEXT,
    depth1_id TEXT,
    depth2_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_topic_tree_leaf ON topic_tree_membership(leaf_node_id);
CREATE INDEX IF NOT EXISTS idx_topic_tree_d1 ON topic_tree_membership(depth1_id);
CREATE INDEX IF NOT EXISTS idx_topic_tree_d2 ON topic_tree_membership(depth2_id);

CREATE TABLE IF NOT EXISTS chat_geo_edges (
    src_chat_id TEXT NOT NULL,
    dst_chat_id TEXT NOT NULL,
    weight REAL NOT NULL,
    edge_type TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (src_chat_id, dst_chat_id, edge_type)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_chat_geo_edges_type ON chat_geo_edges(edge_type, weight DESC);

CREATE TABLE IF NOT EXISTS chat_geo_landmarks (
    slot INTEGER PRIMARY KEY,
    chat_id TEXT NOT NULL
);
"""


def apply_v230_schema(con: sqlite3.Connection) -> None:
    """Apply idempotent v2.3.0 tables and columns (chunk_embeddings, spans, 7x7x7 topic tree, geo graph, memory lifecycle)."""
    _exec_ddl_statements(con, V230_SCHEMA)

    # Safe idempotent ALTER TABLE additions
    alter_specs = [
        ("chunks", "m_start", "INTEGER"),
        ("chunks", "c_start", "INTEGER"),
        ("chunks", "m_end", "INTEGER"),
        ("chunks", "c_end", "INTEGER"),
        ("kg_edges", "mention_count", "INTEGER DEFAULT 1"),
        ("memory_notes", "room_id", "INTEGER DEFAULT 0"),
        ("memory_notes", "omega_tier", "INTEGER DEFAULT 3"),
        ("memory_notes", "memory_tier", "TEXT DEFAULT 'active'"),
    ]
    cols_cache: dict[str, set[str]] = {}
    for tbl, col_name, col_def in alter_specs:
        if tbl not in cols_cache:
            try:
                cols_cache[tbl] = {r[1] for r in con.execute(f"PRAGMA table_info({tbl})")}
            except Exception:
                cols_cache[tbl] = set()
        if col_name not in cols_cache[tbl]:
            try:
                con.execute(f"ALTER TABLE {tbl} ADD COLUMN {col_name} {col_def}")
                cols_cache[tbl].add(col_name)
            except sqlite3.OperationalError:
                pass
            except Exception as e:
                print(f"[db] v2.3.0 alter notice ({tbl}.{col_name}): {e}")
    con.commit()


def _slug_workspace(ws: str | None) -> str:
    from .workspace_router import WorkspaceRouter
    return WorkspaceRouter.slugify(ws or "default")


def get_workspace_db_path(workspace: str | None = None, *, create_dirs: bool = True) -> Path:
    from .workspace_router import WorkspaceRouter
    router = WorkspaceRouter(ROOT, DB_PATH)
    router.workspaces_dir = WORKSPACES_DIR
    return router.get_db_path(workspace, create_dirs=create_dirs)


def list_workspace_dbs() -> list[dict]:
    out = [{"workspace": "default", "path": str(DB_PATH), "exists": DB_PATH.exists()}]
    if WORKSPACES_DIR.exists():
        for d in sorted(WORKSPACES_DIR.iterdir()):
            p = d / "chats.sqlite"
            if d.is_dir() and p.exists():
                out.append({"workspace": d.name, "path": str(p), "exists": True})
    return out


def init_db(db_path: Path | None = None, workspace: str | None = None):
    """Run once on startup to configure WAL mode, tables, and migrations."""
    target_db = Path(db_path) if db_path is not None else (get_workspace_db_path(workspace) if workspace else DB_PATH)
    target_db.parent.mkdir(parents=True, exist_ok=True)
    CANVASES_DIR.mkdir(parents=True, exist_ok=True)
    DRAFTS_DIR.mkdir(parents=True, exist_ok=True)
    sep_cv = (db_path is None and workspace is None and is_separate_canvases_db())
    if sep_cv:
        init_canvases_db(get_canvases_db_path())
    con = sqlite3.connect(target_db, timeout=30)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout = 30000")
        _exec_ddl_statements(con, SCHEMA)
        con.commit()
        if sep_cv:
            # Remove empty canvases table/triggers from main so attached canvases_db resolves all queries
            has_cv = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='canvases'").fetchone()
            if has_cv:
                cnt = con.execute("SELECT COUNT(*) FROM canvases").fetchone()[0]
                if cnt == 0:
                    for trig in ("canvases_ai", "canvases_ad", "canvases_au"):
                        con.execute(f"DROP TRIGGER IF EXISTS {trig}")
                    con.execute("DROP TABLE IF EXISTS canvases_fts")
                    con.execute("DROP TABLE IF EXISTS canvases")
                    con.commit()
            escaped = str(get_canvases_db_path()).replace("'", "''")
            con.execute(f"ATTACH DATABASE '{escaped}' AS canvases_db")
        cols = [r[1] for r in con.execute("PRAGMA table_info(chats)")]
        if "url" not in cols:
            con.execute("ALTER TABLE chats ADD COLUMN url TEXT")
            con.commit()
        if "src_path" not in cols:
            con.execute("ALTER TABLE chats ADD COLUMN src_path TEXT")
            con.commit()
        if "served_files_json" not in cols:
            con.execute("ALTER TABLE chats ADD COLUMN served_files_json TEXT DEFAULT '[]'")
            con.commit()
        from .arm_organize import ensure_organize_columns
        ensure_organize_columns(con)
        from .task_board import ensure_task_columns
        ensure_task_columns(con)
        from .share_comments import ensure_share_comments_schema
        ensure_share_comments_schema(con)
        con.execute("CREATE INDEX IF NOT EXISTS idx_chats_url ON chats(url)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_chats_topic ON chats(topic_id, updated DESC)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_chats_updated ON chats(updated DESC)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_chats_src_path ON chats(src_path)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_chats_source_mtime ON chats(source, src_mtime)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_chunks_chat_idx ON chunks(chat_id, idx)")
        con.execute("DROP INDEX IF EXISTS chunks_chat")
        try:
            _chat_cols_set = {r[1] for r in con.execute("PRAGMA table_info(chats)")}
            if "sync_status" in _chat_cols_set:
                con.execute("CREATE INDEX IF NOT EXISTS idx_chats_sync_status ON chats(sync_status) WHERE sync_status IN ('out_of_sync', 'mcp_snapshot')")
        except sqlite3.OperationalError:
            pass
        try:
            con.execute("CREATE INDEX IF NOT EXISTS idx_canvases_file_path ON canvases(file_path)")
        except sqlite3.OperationalError:
            pass
        try:
            con.execute("CREATE INDEX IF NOT EXISTS idx_memory_notes_parent_status ON memory_notes(parent_id, status)")
        except sqlite3.OperationalError:
            pass
        try:
            con.execute("CREATE INDEX IF NOT EXISTS idx_scribe_chat_updated ON scribe_entries(chat_id, updated)")
        except sqlite3.OperationalError:
            pass
        # Ensure memory_notes has bi-temporal columns on existing DBs
        note_cols = [r[1] for r in con.execute("PRAGMA table_info(memory_notes)")]
        for col_name, col_def in [
            ("category", "TEXT DEFAULT 'general'"),
            ("entity_key", "TEXT DEFAULT ''"),
            ("status", "TEXT DEFAULT 'active'"),
            ("superseded_by", "INTEGER"),
            ("valid_from", "TEXT"),
            ("valid_to", "TEXT"),
            ("expires_at", "TEXT"),
            ("workspace", "TEXT DEFAULT 'default'"),
        ]:
            if col_name not in note_cols:
                con.execute(f"ALTER TABLE memory_notes ADD COLUMN {col_name} {col_def}")
                con.commit()

        con.execute("CREATE INDEX IF NOT EXISTS idx_memory_notes_status ON memory_notes(status, updated DESC)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_memory_notes_entity ON memory_notes(entity_key, status, valid_from DESC)")
        has_active_entity_idx = (
            con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_memory_notes_active_entity'"
            ).fetchone()
            is not None
        )
        if not has_active_entity_idx:
            # Normalize NULL/empty status and deduplicate per workspace before unique index creation
            con.execute("UPDATE memory_notes SET status = 'active' WHERE status IS NULL OR status = ''")
            con.execute("""
                UPDATE memory_notes
                SET status = 'superseded', valid_to = COALESCE(NULLIF(valid_to, ''), updated)
                WHERE entity_key != '' AND status = 'active'
                  AND id NOT IN (
                      SELECT MAX(id) FROM memory_notes
                      WHERE entity_key != '' AND status = 'active'
                      GROUP BY COALESCE(workspace, 'default'), entity_key
                  )
            """)
            con.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_notes_active_entity
                ON memory_notes(workspace, entity_key)
                WHERE entity_key != '' AND status = 'active'
            """)
        con.commit()

        # Apply v1.7.0 schema (workspace columns/indexes, memory_notes_fts, kg_nodes, kg_edges)
        apply_v170_schema(con)

        # Apply v2.3.0 schema (chunk_embeddings, spans, 7x7x7 topic tree, geo graph, memory lifecycle)
        apply_v230_schema(con)

        # v2.2.0: Migrate FTS5 virtual tables from tokenchars to porter unicode61 remove_diacritics 1
        migrate_fts_tokenizers(con)

        # Ensure fragile triggers that cause "database disk image is malformed" are dropped
        con.execute("DROP TRIGGER IF EXISTS chunks_ai")
        con.execute("DROP TRIGGER IF EXISTS chunks_ad")
        con.execute("DROP TRIGGER IF EXISTS chunks_au")
        con.commit()

        # Verify chunks_fts is populated AND passes a fast bm25 health probe
        try:
            fts_count = _fts_indexed_count(con, "chunks_fts")
            chunks_count = con.execute("SELECT count(*) FROM chunks").fetchone()[0]
            fts_healthy = (fts_count == chunks_count)
            if fts_healthy and chunks_count > 0:
                try:
                    con.execute(
                        'SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH \'"the" OR "chat"\' ORDER BY bm25(chunks_fts) LIMIT 1'
                    ).fetchall()
                except (sqlite3.OperationalError, sqlite3.DatabaseError):
                    fts_healthy = False
            if not fts_healthy:
                repair_chunks_fts(con)
        except Exception as e:
            print(f"[db] FTS5 check notice: {e}")
    finally:
        con.close()



def _maybe_decompress(val):
    if type(val) is bytes:
        if len(val) >= 4 and val[:4] == TEXT_ZLIB_MAGIC:
            return decompress_text(val, raw_on_error=True)
        return val
    if isinstance(val, (bytearray, memoryview)):
        mv = memoryview(val)
        if len(mv) >= 4 and mv[:4].tobytes() == TEXT_ZLIB_MAGIC:
            return decompress_text(val, raw_on_error=True)
    return val


@lru_cache(maxsize=256)
def _col_index_for(cols: tuple[str, ...]) -> dict[str, int]:
    index: dict[str, int] = {}
    for i, c in enumerate(cols):
        cl = c.lower()
        if cl not in index:
            index[cl] = i
    return index


class DecompressingRow:
    """Drop-in sqlite3.Row replacement that transparently decompresses Z6 zlib-compressed text BLOBs."""

    __slots__ = ("_cols", "_vals", "_index")

    def __init__(self, cursor, row):
        cols = tuple(d[0] for d in cursor.description) if cursor.description else ()
        self._cols = cols
        self._vals = tuple(_maybe_decompress(v) for v in row)
        self._index = _col_index_for(cols)

    def keys(self):
        return list(self._cols)

    def __len__(self):
        return len(self._vals)

    def __iter__(self):
        return iter(self._vals)

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return self._vals[key]
        if isinstance(key, str):
            idx = self._index.get(key.lower())
            if idx is None:
                raise IndexError(f"No item with that key: {key!r}")
            return self._vals[idx]
        raise TypeError(f"Row indices must be integers, slices, or str, not {type(key).__name__}")

    def __eq__(self, other):
        if isinstance(other, DecompressingRow):
            return self._vals == other._vals
        if isinstance(other, tuple):
            return self._vals == other
        return NotImplemented

    def __hash__(self):
        return hash(self._vals)

    def __repr__(self):
        return f"DecompressingRow({dict(zip(self._cols, self._vals))!r})"


CANVAS_POINTER_PREVIEW_CHARS = 400

CANVASES_STANDALONE_SCHEMA = """
CREATE TABLE IF NOT EXISTS canvases (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    type TEXT,
    file_path TEXT,
    workspace TEXT DEFAULT 'default',
    updated TEXT NOT NULL,
    summary TEXT DEFAULT '',
    tags_json TEXT DEFAULT '{}',
    project_name TEXT DEFAULT '',
    first_seen TEXT DEFAULT '',
    summarized_at TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_canvases_updated ON canvases(updated DESC);
CREATE INDEX IF NOT EXISTS idx_canvases_chat ON canvases(chat_id);
CREATE INDEX IF NOT EXISTS idx_canvases_project ON canvases(project_name, updated DESC);
CREATE INDEX IF NOT EXISTS idx_canvases_workspace ON canvases(workspace, updated DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS canvases_fts USING fts5(
    title,
    content,
    chat_id UNINDEXED,
    content='canvases',
    content_rowid='rowid',
    tokenize="porter unicode61 remove_diacritics 1"
);

CREATE TRIGGER IF NOT EXISTS canvases_ai AFTER INSERT ON canvases BEGIN
    INSERT INTO canvases_fts(rowid, title, content, chat_id)
    VALUES (new.rowid, new.title, new.content, new.chat_id);
END;

CREATE TRIGGER IF NOT EXISTS canvases_ad AFTER DELETE ON canvases BEGIN
    INSERT INTO canvases_fts(canvases_fts, rowid, title, content, chat_id)
    VALUES ('delete', old.rowid, old.title, old.content, old.chat_id);
END;

CREATE TRIGGER IF NOT EXISTS canvases_au AFTER UPDATE ON canvases BEGIN
    INSERT INTO canvases_fts(canvases_fts, rowid, title, content, chat_id)
    VALUES ('delete', old.rowid, old.title, old.content, old.chat_id);
    INSERT INTO canvases_fts(rowid, title, content, chat_id)
    VALUES (new.rowid, new.title, new.content, new.chat_id);
END;
"""


def is_separate_canvases_db() -> bool:
    """Return True when canvases live in dedicated data/canvases.sqlite instead of chats.sqlite."""
    env_v = os.environ.get("CHAT_CONTEXT_SEPARATE_CANVASES_DB", "").strip().lower()
    if env_v in ("1", "true", "yes", "on"):
        return True
    if env_v in ("0", "false", "no", "off"):
        return False
    try:
        from .config import load_config
        cfg = load_config()
        if isinstance(cfg, dict) and "separate_canvases_db" in cfg:
            return bool(cfg["separate_canvases_db"])
    except Exception as exc:
        print(f"[db] is_separate_canvases_db config read failed: {exc}", flush=True)
    return False


def get_canvases_db_path() -> Path:
    """Return the dedicated SQLite path for Canvases index/pointers."""
    env_p = os.environ.get("CHAT_CONTEXT_CANVASES_DB", "").strip()
    if env_p:
        return Path(env_p).expanduser()
    return DB_PATH.parent / "canvases.sqlite"


def init_canvases_db(db_path: Path | None = None):
    """Initialize standalone canvases.sqlite schema (pointer index + FTS5)."""
    target_db = Path(db_path) if db_path is not None else get_canvases_db_path()
    target_db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(target_db, timeout=30)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=30000")
        _exec_ddl_statements(con, CANVASES_STANDALONE_SCHEMA)
        cols = {r[1] for r in con.execute("PRAGMA table_info(canvases)").fetchall()}
        for col, col_def in (
            ("summary", "TEXT DEFAULT ''"),
            ("tags_json", "TEXT DEFAULT '{}'"),
            ("project_name", "TEXT DEFAULT ''"),
            ("first_seen", "TEXT DEFAULT ''"),
            ("summarized_at", "TEXT DEFAULT ''"),
        ):
            if col not in cols:
                con.execute(f"ALTER TABLE canvases ADD COLUMN {col} {col_def}")
        con.execute("CREATE INDEX IF NOT EXISTS idx_canvases_project ON canvases(project_name, updated DESC)")
        try:
            migrate_fts_tokenizers(con)
        except Exception:
            pass
        con.commit()
    finally:
        con.close()


_BINARY_CANVAS_EXTS = frozenset({
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar",
    ".sqlite", ".sqlite3", ".db", ".wal", ".shm",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif", ".ico",
    ".pdf", ".bin", ".exe", ".dll", ".pyd", ".pyc", ".pyo", ".npy", ".npz",
})
_SENSITIVE_CANVAS_FILENAMES = frozenset({
    "api_token.txt", "sessions.json", "share_keys.json",
    "self_dev_config.json", "config.json", ".env",
})


def _is_safe_canvas_disk_path(p: Path) -> bool:
    if p.suffix.lower() in _BINARY_CANVAS_EXTS:
        return False
    if p.name.lower() in _SENSITIVE_CANVAS_FILENAMES:
        return False
    try:
        resolved = p.resolve()
    except OSError:
        return False
    if resolved.name.lower() in _SENSITIVE_CANVAS_FILENAMES:
        return False
    safe_roots: list[Path] = [
        CANVASES_DIR,
        ROOT / "data" / "canvases",
        ROOT / "data" / "apps",
        ROOT / "data" / "uploads",
        ROOT / "data" / "mcp_uploads",
        ROOT / "data" / "working_cache",
        DB_PATH.parent / "canvases",
        DB_PATH.parent / "apps",
    ]
    try:
        from .config import get_allowed_folders
        safe_roots.extend(get_allowed_folders())
    except Exception:
        pass
    for base in safe_roots:
        try:
            if resolved.is_relative_to(base.resolve()):
                return True
        except OSError:
            continue
    return False


import threading as _cache_threading

_CANVAS_FILE_CACHE: dict[str, tuple[int, int, str]] = {}
_CANVAS_FILE_CACHE_LOCK = _cache_threading.Lock()
_CANVAS_FILE_CACHE_MAX = 8
_CANVAS_FILE_CACHE_MAX_BYTES = 4 * 1024 * 1024


def _parse_mmap_mb() -> int:
    try:
        return max(0, int(os.environ.get("CHAT_CONTEXT_MMAP_MB", "0") or 0))
    except (ValueError, TypeError):
        return 0


def resolve_canvas_content(file_path: str | None, stored_content: Any) -> str:
    """Load full canvas text from `file_path` on disk when safe and text-based; fall back to stored DB content."""
    fp = str(file_path or "").strip()
    if fp:
        try:
            p = Path(fp)
            if p.is_file() and _is_safe_canvas_disk_path(p):
                st = p.stat()
                key = str(p.resolve())
                with _CANVAS_FILE_CACHE_LOCK:
                    cached = _CANVAS_FILE_CACHE.get(key)
                if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                    return cached[2]
                txt = p.read_text(encoding="utf-8", errors="replace")
                if st.st_size <= _CANVAS_FILE_CACHE_MAX_BYTES:
                    with _CANVAS_FILE_CACHE_LOCK:
                        if len(_CANVAS_FILE_CACHE) >= _CANVAS_FILE_CACHE_MAX:
                            _CANVAS_FILE_CACHE.pop(next(iter(_CANVAS_FILE_CACHE)), None)
                        _CANVAS_FILE_CACHE[key] = (st.st_mtime_ns, st.st_size, txt)
                return txt
        except OSError:
            pass
    return decompress_text(stored_content or "")


def make_canvas_db_content(file_path: str | None, full_content: str) -> str:
    """Return compact ~400-char preview for DB when `file_path` exists on disk as a safe text file, else full content."""
    fp = str(file_path or "").strip()
    if fp:
        try:
            p = Path(fp)
            if p.is_file() and _is_safe_canvas_disk_path(p):
                return (full_content or "")[:CANVAS_POINTER_PREVIEW_CHARS]
        except OSError:
            pass
    return full_content or ""


def connect(db_path: Path | None = None, workspace: str | None = None):
    """Fast connection factory for active queries."""
    target_db = Path(db_path) if db_path is not None else (get_workspace_db_path(workspace) if workspace else DB_PATH)
    target_db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(target_db, timeout=30, check_same_thread=False)
    try:
        con.row_factory = DecompressingRow
        _ensure_wal_once(con, target_db)
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("PRAGMA busy_timeout = 30000")
        con.execute("PRAGMA synchronous = NORMAL")
        con.execute("PRAGMA temp_store = MEMORY")
        con.execute("PRAGMA cache_size = -16384")
        con.execute("PRAGMA journal_size_limit = 67108864")
        _mmap_mb = _parse_mmap_mb()
        con.execute(f"PRAGMA mmap_size = {_mmap_mb * 1024 * 1024}")
        if db_path is None and (not workspace or workspace == "default") and is_separate_canvases_db():
            cv_db = get_canvases_db_path()
            if cv_db.resolve() != target_db.resolve():
                if not cv_db.exists():
                    init_canvases_db(cv_db)
                escaped = str(cv_db).replace("'", "''")
                con.execute(f"ATTACH DATABASE '{escaped}' AS canvases_db")
        return con
    except Exception:
        con.close()
        raise


def connect_canvases(init: bool = False):
    """Open a direct connection to data/canvases.sqlite."""
    target_db = get_canvases_db_path()
    if init or not target_db.exists():
        init_canvases_db(target_db)
    con = sqlite3.connect(target_db, timeout=30, check_same_thread=False)
    try:
        con.row_factory = DecompressingRow
        _ensure_wal_once(con, target_db)
        con.execute("PRAGMA busy_timeout = 30000")
        con.execute("PRAGMA synchronous = NORMAL")
        con.execute("PRAGMA cache_size = -16384")
        con.execute("PRAGMA journal_size_limit = 67108864")
        _mmap_mb = _parse_mmap_mb()
        con.execute(f"PRAGMA mmap_size = {_mmap_mb * 1024 * 1024}")
        return con
    except Exception:
        con.close()
        raise


import threading as _threading
import time as _time

# Shared in-process write lock so background threads (ingest_antigravity, watchers,
# API ingest) queue up cleanly instead of colliding on SQLite's busy_timeout.
CHATS_WRITE_LOCK = _threading.RLock()
SCRIBE_WRITE_LOCK = _threading.RLock()
_SCRIBE_READY_PATHS: set[tuple[str, int]] = set()


def run_with_sqlite_retry(fn, *, con=None, lock=None, delays=(0.3, 0.8, 1.5, 3.0)):
    """Execute a SQLite write callable under a shared lock with backoff retry on lock errors."""
    eff_lock = CHATS_WRITE_LOCK if lock is None else lock
    last_err = None
    for attempt in range(len(delays) + 1):
        with eff_lock:
            try:
                return fn()
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if "locked" not in msg and "busy" not in msg:
                    raise
                last_err = exc
                if con is not None and getattr(con, "in_transaction", False):
                    try:
                        con.rollback()
                    except Exception:
                        pass
        if attempt < len(delays):
            _time.sleep(delays[attempt])
    raise last_err


WRITE_MODE_SCOPES = {
    "memory": "memory_write_mode",
    "board": "board_write_mode",
    "file": "file_write_mode",
    "canvas": "canvas_write_mode",
}


def get_write_mode(scope: str = "memory", root_dir: Path | None = None) -> str:
    """Return 'auto' or 'review' for scope ('memory', 'board', 'file', 'canvas')."""
    key = WRITE_MODE_SCOPES.get(str(scope or "memory").strip().lower())
    if not key:
        return "auto"
    if root_dir is None:
        try:
            from .config import load_config
            cfg = load_config()
            if isinstance(cfg, dict):
                raw = str(cfg.get(key) or "").strip().lower()
                if raw in ("auto", "review"):
                    return raw
        except Exception as exc:
            print(f"[db] get_write_mode({scope}) config read failed: {exc}", flush=True)
        return "auto"
    cfg_path = Path(root_dir) / "config.json"
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            if isinstance(cfg, dict):
                raw = str(cfg.get(key) or "").strip().lower()
                if raw in ("auto", "review"):
                    return raw
        except Exception as exc:
            print(f"[db] get_write_mode({scope}) file read failed: {exc}", flush=True)
    return "auto"


def get_all_write_modes(root_dir: Path | None = None) -> dict[str, str]:
    return {scope: get_write_mode(scope, root_dir=root_dir) for scope in WRITE_MODE_SCOPES}


def set_write_mode(scope: str, mode: str, root_dir: Path | None = None) -> str:
    """Persist write mode ('auto' or 'review') for a given scope into config.json atomically."""
    import tempfile
    key = WRITE_MODE_SCOPES.get(str(scope or "").strip().lower())
    if not key:
        raise ValueError(f"Unknown write mode scope: {scope}")
    norm = str(mode or "").strip().lower()
    if norm not in ("auto", "review"):
        norm = "auto"
    if root_dir is None:
        from .config import CONFIG_PATH, load_config, save_config
        if CONFIG_PATH.is_file():
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
            if not isinstance(loaded, dict):
                raise ValueError(f"Refusing to overwrite non-object config: {CONFIG_PATH}")
        cfg = load_config()
        cfg[key] = norm
        save_config(cfg)
        return norm
    cfg_path = Path(root_dir) / "config.json"
    cfg: dict = {}
    if cfg_path.is_file():
        loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        if not isinstance(loaded, dict):
            raise ValueError(f"Refusing to overwrite non-object config: {cfg_path}")
        cfg = loaded
    cfg[key] = norm
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(cfg, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".config_", suffix=".tmp", dir=str(cfg_path.parent))
    fd_closed = False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd_closed = True
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, cfg_path)
    except Exception:
        if not fd_closed:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return norm


def get_memory_write_mode(root_dir: Path | None = None) -> str:
    """Return 'auto' or 'review' from config.json (default 'auto')."""
    return get_write_mode("memory", root_dir=root_dir)


def set_memory_write_mode(mode: str, root_dir: Path | None = None) -> str:
    """Persist memory_write_mode ('auto' or 'review') to config.json."""
    return set_write_mode("memory", mode, root_dir=root_dir)


def ensure_pending_memory_writes_schema(con) -> None:
    con.execute(
        """CREATE TABLE IF NOT EXISTS pending_memory_writes (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               title TEXT NOT NULL,
               content TEXT NOT NULL,
               tags TEXT DEFAULT '',
               category TEXT DEFAULT 'general',
               entity_key TEXT DEFAULT '',
               workspace TEXT DEFAULT 'default',
               payload_json TEXT NOT NULL,
               status TEXT NOT NULL DEFAULT 'pending',
               created TEXT NOT NULL,
               reviewed_at TEXT
           )"""
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_pmw_status ON pending_memory_writes(status, id DESC)")


def stage_pending_memory_write(
    con,
    *,
    title: str,
    content: str,
    tags: str = "",
    category: str = "general",
    entity_key: str = "",
    workspace: str = "default",
    payload: dict | None = None,
) -> dict:
    from datetime import datetime, timezone
    with CHATS_WRITE_LOCK:
        ensure_pending_memory_writes_schema(con)
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        pj = json.dumps(payload or {"title": title, "content": content, "tags": tags, "category": category, "entity_key": entity_key, "workspace": workspace})
        cur = con.execute(
            """INSERT INTO pending_memory_writes(title, content, tags, category, entity_key, workspace, payload_json, status, created)
               VALUES(?,?,?,?,?,?,?, 'pending', ?)""",
            (title, content, tags, category, entity_key, workspace, pj, now),
        )
        con.commit()
    return {"id": int(cur.lastrowid), "status": "pending", "created": now}


def migrate_canvases_db(enable: bool = True, trim_pointers: bool = True) -> dict[str, Any]:
    """Move canvases between chats.sqlite and dedicated data/canvases.sqlite (with optional disk-pointer trimming)."""
    from .config import load_config, save_config
    cv_db = get_canvases_db_path()
    before_chats_mb = round(DB_PATH.stat().st_size / (1024 * 1024), 2) if DB_PATH.exists() else 0.0

    if enable:
        with CHATS_WRITE_LOCK:
            init_canvases_db(cv_db)
            src = sqlite3.connect(DB_PATH, timeout=60)
            src.row_factory = DecompressingRow
            dst = sqlite3.connect(cv_db, timeout=60)
            migrated = 0
            trimmed = 0
            try:
                has_canvases = src.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='canvases'"
                ).fetchone()
                if has_canvases:
                    cur = src.execute("SELECT * FROM canvases")
                    while True:
                        batch = cur.fetchmany(200)
                        if not batch:
                            break
                        for row in batch:
                            d = dict(row)
                            fp = str(d.get("file_path") or "").strip()
                            raw_c = decompress_text(d.get("content") or "")
                            store_c = make_canvas_db_content(fp, raw_c) if trim_pointers else raw_c
                            if trim_pointers and len(store_c) < len(raw_c):
                                trimmed += 1
                            dst.execute(
                                """INSERT OR REPLACE INTO canvases(
                                       id, chat_id, title, content, type, file_path, workspace, updated,
                                       summary, tags_json, project_name, first_seen, summarized_at
                                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                (
                                    d.get("id"), d.get("chat_id") or "", d.get("title") or "", store_c,
                                    d.get("type") or "", fp, d.get("workspace") or "default", d.get("updated") or "",
                                    d.get("summary") or "", d.get("tags_json") or "{}",
                                    d.get("project_name") or "", d.get("first_seen") or "", d.get("summarized_at") or "",
                                ),
                            )
                            migrated += 1
                        dst.commit()
                    src_count = int(src.execute("SELECT COUNT(*) FROM canvases").fetchone()[0])
                    dst_count = int(dst.execute("SELECT COUNT(*) FROM canvases").fetchone()[0])
                    if dst_count < src_count:
                        raise RuntimeError(
                            f"Canvas migration count mismatch (src={src_count}, dst={dst_count}); aborting before dropping source tables"
                        )
                    cfg = load_config()
                    cfg["separate_canvases_db"] = True
                    save_config(cfg)
                    for trig in ("canvases_ai", "canvases_ad", "canvases_au"):
                        src.execute(f"DROP TRIGGER IF EXISTS {trig}")
                    src.execute("DROP TABLE IF EXISTS canvases_fts")
                    src.execute("DROP TABLE IF EXISTS canvases")
                    src.commit()
                    try:
                        src.execute("VACUUM")
                    except sqlite3.OperationalError:
                        pass
                else:
                    cfg = load_config()
                    cfg["separate_canvases_db"] = True
                    save_config(cfg)
            finally:
                src.close()
                dst.close()

        after_chats_mb = round(DB_PATH.stat().st_size / (1024 * 1024), 2) if DB_PATH.exists() else 0.0
        canvases_mb = round(cv_db.stat().st_size / (1024 * 1024), 2) if cv_db.exists() else 0.0
        return {
            "ok": True,
            "separate_canvases_db": True,
            "migrated": migrated,
            "trimmed_to_pointers": trimmed,
            "chats_db_before_mb": before_chats_mb,
            "chats_db_after_mb": after_chats_mb,
            "canvases_db_mb": canvases_mb,
        }

    # Disable: move canvases back into chats.sqlite
    init_db(DB_PATH)
    src = sqlite3.connect(cv_db, timeout=60) if cv_db.exists() else None
    dst = sqlite3.connect(DB_PATH, timeout=60)
    restored = 0
    try:
        if src is not None:
            src.row_factory = DecompressingRow
            rows = src.execute("SELECT * FROM canvases").fetchall()
            with CHATS_WRITE_LOCK:
                for row in rows:
                    d = dict(row)
                    dst.execute(
                        """INSERT OR REPLACE INTO canvases(
                               id, chat_id, title, content, type, file_path, workspace, updated,
                               summary, tags_json, project_name, first_seen, summarized_at
                           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            d.get("id"), d.get("chat_id") or "", d.get("title") or "", d.get("content") or "",
                            d.get("type") or "", d.get("file_path") or "", d.get("workspace") or "default",
                            d.get("updated") or "", d.get("summary") or "", d.get("tags_json") or "{}",
                            d.get("project_name") or "", d.get("first_seen") or "", d.get("summarized_at") or "",
                        ),
                    )
                    restored += 1
                dst.commit()
    finally:
        if src is not None:
            src.close()
        dst.close()
    cfg = load_config()
    cfg["separate_canvases_db"] = False
    save_config(cfg)
    after_chats_mb = round(DB_PATH.stat().st_size / (1024 * 1024), 2) if DB_PATH.exists() else 0.0
    return {"ok": True, "separate_canvases_db": False, "restored": restored, "chats_db_after_mb": after_chats_mb}


def get_scribe_db_path() -> Path:
    """Return the dedicated SQLite path for Auto-Scribe entries.

    Order of precedence:
      1. CHAT_CONTEXT_SCRIBE_DB environment variable
      2. `scribe_db_path` in config.json (if non-empty)
      3. `DB_PATH.parent / "scribe.sqlite"` (keeps chats.sqlite lean and tests isolated)
    """
    env_p = os.environ.get("CHAT_CONTEXT_SCRIBE_DB", "").strip()
    if env_p:
        return Path(env_p).expanduser()
    try:
        from .config import load_config
        cfg = load_config()
        if isinstance(cfg, dict) and str(cfg.get("scribe_db_path") or "").strip():
            return Path(str(cfg["scribe_db_path"]).strip()).expanduser()
    except Exception:
        pass
    return DB_PATH.parent / "scribe.sqlite"


def connect_scribe(init: bool = False):
    """Open a connection to the dedicated Auto-Scribe SQLite database."""
    target_db = get_scribe_db_path()
    try:
        resolved_str = str(target_db.resolve())
    except OSError:
        resolved_str = str(target_db)
    exists = target_db.exists()
    key: tuple[str, int] | None = None
    if exists:
        try:
            key = (resolved_str, int(target_db.stat().st_ctime_ns))
        except OSError:
            key = None
    needs_init = (not exists) or (init and (key is None or key not in _SCRIBE_READY_PATHS))
    if needs_init:
        with SCRIBE_WRITE_LOCK:
            exists_now = target_db.exists()
            key_now: tuple[str, int] | None = None
            if exists_now:
                try:
                    key_now = (resolved_str, int(target_db.stat().st_ctime_ns))
                except OSError:
                    key_now = None
            if (not exists_now) or (init and (key_now is None or key_now not in _SCRIBE_READY_PATHS)):
                init_db(db_path=target_db)
                try:
                    _SCRIBE_READY_PATHS.add((resolved_str, int(target_db.stat().st_ctime_ns)))
                except OSError:
                    pass
    return connect(db_path=target_db)


def is_gdrive_stub(
    canvas_type: str | None = "",
    content: str | None = "",
    canvas_id: str | None = "",
) -> bool:
    """Return True if a canvas record is an unhydrated Google Drive / Workspace link stub."""
    if str(canvas_type or "").strip().lower() == "gdrive_link":
        return True
    body = str(content or "").lstrip()
    if not body:
        return False
    head = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", body[:600])
    if head.startswith("Google Workspace Artifact (") and (
        len(body) < 450 or str(canvas_id or "").startswith("gdrive-") or not canvas_id
    ):
        return True
    return False


def gdrive_stub_sql(alias: str = "cv", *, exclude: bool = True) -> str:
    """Return SQL predicate matching (or excluding) unhydrated Google Drive link stubs."""
    p = f"{alias}." if alias else ""
    match = (
        f"(LOWER(COALESCE({p}type, '')) = 'gdrive_link' "
        f"OR (typeof({p}content) = 'text' AND {p}content LIKE 'Google Workspace Artifact (%' AND LENGTH({p}content) < 450))"
    )
    return f"NOT {match}" if exclude else match
