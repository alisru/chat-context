# 03. Architecture & How It Works

This technical guide explains how **Chat Context** works under the hood: data flow, database structure, search algorithms, and synchronization loops.

---

## 1. High-Level System Architecture

```mermaid
flowchart TD
    subgraph Browser ["Web Browser (Gemini Web)"]
        DOM["Gemini Web DOM\n(user-query / model-response / canvas)"]
        CS["content.js\n(DOM Extractor & MutationObserver)"]
        BG["background.js\n(MV3 Service Worker Relay)"]
        Drawer["Context Drawer (Alt+C)\n(Search, Related, Inject)"]
        
        DOM -->|Mutations| CS
        CS -->|chrome.runtime.sendMessage| BG
        BG -->|Fetch HTTP POST| Server
        Drawer <-->|Query / Response| BG
    end

    subgraph Backend ["Local Server (FastAPI on :8767)"]
        Server["ctx.server\n(FastAPI API + /mcp Endpoints)"]
        MCP["ctx.mcp_server\n(19 AI Memory Bank Tools)"]
        Ingest["ctx.ingest\n(URL Normalizer & Cumulative Merge)"]
        DB[(SQLite Database\ndata/chats.sqlite)]
        FTS[(SQLite FTS5\nchunks_fts)]
        EmbedWorker["ctx.embed\n(Local fastembed ONNX)"]
        ClusterWorker["ctx.topics\n(Hierarchical Clustering)"]
        ExportEngine["ctx.export\n(Markdown, HTML, JSON, ZIP)"]
        CanvasSync["cloud_sync\n(Git & Google Drive Loop)"]

        Server --> Ingest
        Server --> MCP
        MCP --> DB
        Ingest --> DB
        Ingest --> FTS
        Server --> ExportEngine
        ExportEngine --> DB
        
        DB -.->|Pending chunks| EmbedWorker
        EmbedWorker -->|Write vectors| DB
        DB -.->|Chat vectors| ClusterWorker
        ClusterWorker -->|Assign topic_id| DB
        Ingest -->|Write Markdown| CanvasSync
    end

    subgraph UI ["Static Web UI"]
        WebUI["ui/index.html\n(Vanilla JS SPA on :8767)"]
        WebUI <-->|REST API| Server
    end
```

---

## 2. Core Subsystems

### Subsystem A: The Browser Extension (Manifest V3)
Google Gemini web pages enforce strict **Content Security Policies (CSP)** that prevent scripts on the page from directly calling arbitrary local ports like `http://127.0.0.1:8767`.

1. **Content Script (`content.js`)**:
   - Injected into `https://gemini.google.com/*`, `https://claude.ai/*`, and `https://chatgpt.com/*`.
   - Uses a `MutationObserver` on `document.body` with a 1.5-second debounce timer to observe incoming messages, streaming responses, and scroll-loaded history.
   - Uses a DOM fingerprint and content hash tracking both the first and last message snippets plus canvas lengths to detect prepended or virtualized turns, plus a 1-click `URL` copy button for Turn-1 MCP self-preloading.
   - Uses a 1-second SPA URL polling loop to detect conversation switches.
   - Extracts structured conversation turns from custom elements (`<user-query>`, `<model-response>`).
   - Extracts canvas documents from Gemini markdown elements (`.artifact-container`, `iframe.markdown-canvas-iframe`).
   - Patches Gemini's `@`-mentions custom-MCP menu (`patchGeminiChatContextMentionIcons()`): detects `button.at-mentions-v2-item` rows for **Chat Context** whose `img.at-mentions-v2-item-icon` has an empty `src=""` and injects a Trusted-Types-safe inline `<svg>` matching `ui/icon.svg` via `document.createElementNS` while hiding (not removing) Angular's `<img>` and filtering self-mutations out of the sync `MutationObserver`.
2. **Background Service Worker (`background.js`)**:
   - Acts as a privileged relay. When `content.js` calls `chrome.runtime.sendMessage()`, `background.js` executes the actual `fetch()` call to the local server (`http://127.0.0.1:8767`, with fallback port scanning).
   - Because extensions possess independent origin privileges, requests to local ports are completely exempt from page CSP headers.

---

### Subsystem B: Database Schema (`ctx/db.py`)
All data resides in a single, robust SQLite database (`data/chats.sqlite`). Foreign key constraints are enforced (`PRAGMA foreign_keys = ON`).

```sql
-- 1. High-level conversation metadata
CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY,               -- Canonical ID: e.g. gemini-424c86baff31945d
    source TEXT NOT NULL,              -- gemini, claude, chatgpt, antigravity
    title TEXT NOT NULL,
    started TEXT,                      -- ISO 8601 timestamp
    updated TEXT,                      -- ISO 8601 timestamp
    n_msgs INTEGER DEFAULT 0,
    src_mtime REAL DEFAULT 0,
    topic_id INTEGER REFERENCES topics(id),
    topic_locked INTEGER DEFAULT 0,    -- 1 if manually assigned by user
    emb BLOB,                          -- 384-dimensional chat centroid embedding
    url TEXT                           -- Normalized web URL
);

-- 2. Individual conversation messages
CREATE TABLE IF NOT EXISTS messages (
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,              -- Sequential turn index (0, 1, 2...)
    role TEXT NOT NULL,                -- user, assistant, system
    ts TEXT,
    text TEXT NOT NULL,
    PRIMARY KEY (chat_id, idx)
);

-- 3. Chunked excerpts for fine-grained search
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    text TEXT NOT NULL,
    emb BLOB                           -- 384-dimensional chunk vector
);

-- 4. Full-text search inverted index (FTS5)
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text,
    chat_id UNINDEXED,
    content='chunks',
    content_rowid='id',
    tokenize='porter unicode61 remove_diacritics 1'
);

-- 5. Offline-mined personal acronyms & aliases (v2.2+)
CREATE TABLE IF NOT EXISTS term_aliases (
    acronym TEXT PRIMARY KEY,
    expansion TEXT NOT NULL,
    source_chat_id TEXT,
    updated_at REAL
);

-- 5. Extracted canvas artifacts
CREATE TABLE IF NOT EXISTS canvases (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    type TEXT,
    file_path TEXT,
    updated TEXT NOT NULL
);

-- 6. Dynamic topic clusters
CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    user_named INTEGER DEFAULT 0
);
```

---

### Subsystem C: Non-Destructive Cumulative Merge Protocol

When Gemini renders a long conversation, its frontend virtualizes the DOM to conserve RAM. Earlier turns (messages 1 through 50) are unmounted and disappear from the page when you are at the bottom.

To prevent partial DOM snapshots from deleting earlier history, [`ctx/ingest.py`](../ctx/ingest.py) uses a **non-destructive cumulative merge algorithm**:

```mermaid
flowchart TD
    Incoming["Incoming Ingest Payload\n(Normalized Turns from DOM)"]
    DBHistory["Existing DB Messages\n(Historical Turns 0..N)"]
    
    Incoming --> Compare{"Compare Sequences\n(Normalized Text Comparison)"}
    DBHistory --> Compare
    
    Compare -->|Duplicate / Already Known| Retain["Retain Existing Turn & Timestamp"]
    Compare -->|Brand New Turn| Append["Append as New Message Turn"]
    
    Retain --> MergedSeq["Combined Immutable Sequence"]
    Append --> MergedSeq
    
    MergedSeq --> UpsertChat["Upsert chats Table (Satisfy Foreign Key)"]
    UpsertChat --> UpsertMsgs["INSERT OR REPLACE INTO messages"]
```

1. Existing turns from SQLite are loaded into memory: `existing_msgs`.
2. Any duplicate legacy alias shells (e.g. from earlier random hash IDs) are identified, and their messages are merged into `existing_msgs`.
3. `merge_messages()` aligns incoming turns against historical turns.
4. The canonical `chats` record is upserted **first** so foreign key constraints are satisfied.
5. All turns are committed back to `messages` without running `DELETE FROM messages`.
6. Result: **Zero data loss**, even across infinite virtualized scrolls.

---

### Subsystem D: The Local AI Embedding Pipeline

Chat Context uses the open-source **`sentence-transformers/all-MiniLM-L6-v2`** embedding model:
- Runs locally on your computer's CPU.
- Converts text into **384-dimensional dense vectors**.
- Stored as compact binary blobs (`np.float32.tobytes()`).

#### Background Embedding Worker
When new chats are ingested, text chunks are marked as pending (`emb IS NULL`). A background thread wakes up every 120 seconds (or immediately on manual sync) to:
1. Batch up un-embedded chunks.
2. Run vector encoding through `all-MiniLM-L6-v2`.
3. Store chunk embeddings in the `chunks` table.
4. Compute the chat's centroid embedding (the average vector across all chunks in the conversation) and update `chats.emb`.
5. Run `INSERT INTO chunks_fts(chunks_fts) VALUES('rebuild')` to keep the SQLite FTS5 index 100% synchronised with zero index corruption.

---

### Subsystem E: Hybrid Search Engine (`ctx/search.py`)

When you submit a query in the dashboard or extension drawer, Chat Context runs a two-pronged search:

1. **Exact Keyword Score ($S_{\text{FTS}}$)**:
   - Queries `chunks_fts` using SQLite FTS5 with BM25 ranking.
   - Normalized between 0.0 and 1.0.
2. **Semantic Similarity Score ($S_{\text{Vector}}$)**:
   - Encodes the user's query into a 384-dimensional vector using `all-MiniLM-L6-v2`.
   - Calculates the cosine similarity against all chunk vectors in memory:
     $$S_{\text{Vector}} = \frac{\mathbf{q} \cdot \mathbf{v}}{\|\mathbf{q}\| \|\mathbf{v}\|}$$
3. **Hybrid Score Fusion**:
   $$S_{\text{Hybrid}} = 0.6 \cdot S_{\text{Vector}} + 0.4 \cdot S_{\text{FTS}}$$
4. **Recency Weighting**:
   When sorting by `Recent`, a smooth time-decay multiplier is applied based on the chat's last update timestamp, boosting fresh conversations while maintaining relevance.
5. **Grouping**:
   - `Chat Grouping`: Groups all matching chunks under their parent chat and takes the top score.
   - `Paragraph Grouping`: Renders each paragraph as an independent search result.

---

### Subsystem F: Canvas Extraction & Cloud Sync

Whenever Gemini produces a canvas, Chat Context extracts it directly from the DOM:
1. **Sanitization**: Strips UI export buttons ("Contents Share & Export Create") from titles and text.
2. **Disk Storage**: Writes the document to `chat_context/canvases/<Chat_Name>/<Canvas_Title>.md`.
3. **Database Indexing**: Records the canvas in the `canvases` SQLite table.
4. **Configurable Cloud Sync (`ctx/cloud_sync.py`)**:
   Backups are debounced (30-second delay) and driven by a local configuration file (`config.json`):
   - **Git Auto-Backup**: Automatically stages and commits new or modified canvases to your configured Git remote repository and branch.
   - **Google Drive Sync**: Automatically converts markdown files to native Google Docs using Pandoc and syncs them to your designated Google Drive folder via Rclone.
   - **Zero Hardcoded Secrets**: Settings and folders are configured interactively via `python setup_sync.py` or stored in a git-ignored `config.json` (with `config.example.json` provided for clean repository sharing).

---

### Subsystem G: Export Suite Engine (`ctx/export.py`)

The export suite generates clean deliverables on the fly:
- **Streaming Responses**: Uses FastAPI's `Response` with `Content-Disposition: attachment; filename=...` headers.
- **In-Memory ZIP Archives**: Uses Python's `zipfile` with `io.BytesIO` to package hundreds of chats in seconds without touching temporary disk storage.
- **Path Deduplication**: An automated path registry ensures no collisions occur if two chats share identical titles or canvas names.


---

## v2.2 Architecture Upgrades (Search, Lifecycle & Cross-AI Skills)

- **Modern FastAPI Lifespan (`ctx/server.py`):** Replaced deprecated `@app.on_event("startup")` hooks with FastAPI's `@asynccontextmanager` `lifespan` handler (zero deprecation warnings).
- **Unified Production Search Engine (`ctx/search_engine.py`):** Replaces raw RRF with pre-index `[Prior Context]` & contraction hygiene, `porter unicode61` FTS5 + trigram typo rescue, BM25+/SDM proximity, Mean-Only ABTT (`pc_weight=0.0`) + `int8` funnel, 4-Lane Intent Router + smooth QPP Dynamic Alpha, intent-gated ACT-R recency, Guard-Band OS-CFAR sizing, coverage-guarded GeneralQPP abstention, and graceful `degraded="lexical_only"` fallback.
- **Anti-Clipping Related Matcher (`ctx/topic_matcher.py`):** Upgraded to a score-ranked 180-candidate shortlist, global corpus DF, Mean-Only ABTT, and Guard-Band OS-CFAR so 20–40 chat projects no longer clip at 6–10 matches.
- **Central Cross-AI Skills Library (`ctx/skills_library.py`):** Serves reusable `SKILL.md` files and bundled resources over MCP tools, `skill://` MCP resources, and `/api/skills` REST routes.

For full algorithmic details and benchmark results, see [**05. Search, Topic Matching & Cross-AI Skills Architecture (v2.2)**](05_SEARCH_AND_SKILLS_ARCHITECTURE_V2.2.md).

## v2.2.5–v2.2.6 Architecture Additions (MAIN-World Hook & PARAGON-HQI)

- **MAIN-World Extension Hook (`extension/chrome_extension/gemini_main_hook.js`):** Injected at `document_start` in `world: "MAIN"` on `gemini.google.com` to access `window.monaco.editor.getModels()` cleanly under strict CSP, passively clone live streamed responses (`res.clone()`), and replay learned `batchexecute` RPC payloads (`SNlM0e` + `eptZe`) to the isolated content script via `window.postMessage`.
- **PARAGON-HQI Scoring Layer (`ctx/search_engine.py`):** Layers Dual-Tier Acoustic-Phonetic fuzzy rescue, vectorized $O(K)$ $\chi^{(2)}$ multi-concept conjunction, complementary-bitmask adjacent-turn bridging, anti-burstiness BM25 dampening, zero-norm safe ABTT whitening, EVT-MDL Shannon-bit abstention, and 1D Otsu + OS-CFAR cliff detection onto the v2.2 4-lane pipeline.
---

## v2.3.0 Architectural Additions

v2.3.0 adds five core backend modules and five idempotent SQLite tables (plus safe column extensions) while maintaining 100% backward compatibility with v1.x/v2.x databases:
- **Modules:** `ctx/storage_codec.py`, `ctx/storage_migrate.py`, `ctx/pdx_index.py`, `ctx/geo_tree.py`, `ctx/geo_graph.py`.
- **SQLite Tables (`apply_v230_schema` in `ctx/db.py`):** `chunk_embeddings`, `topic_tree_nodes`, `topic_tree_membership`, `chat_geo_edges WITHOUT ROWID`, and `chat_geo_landmarks`.
- **Column Extensions:** `chunks.(m_start, c_start, m_end, c_end)`, `kg_edges.mention_count`, and `memory_notes.(room_id, omega_tier, memory_tier)`.
- **Sidecar Index:** `data/chunks.pdx` (`PDX2` atomic binary format) loaded lazily by `ctx/server.py` for ~12.6 ms cold-start dense retrieval.

See [**06. Storage & Geometry Architecture (v2.3)**](06_STORAGE_AND_GEOMETRY_ARCHITECTURE_V2.3.md) for full binary layouts, algorithms, and live-scale benchmarks.
