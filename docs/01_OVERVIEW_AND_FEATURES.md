# 01. Overview & Features

## What is Chat Context?

**Chat Context** is an offline personal library and search engine for AI chats. It connects directly to your web browser (**Google Gemini, Anthropic Claude, and OpenAI ChatGPT**) and local files (Antigravity conversation logs, JSON backups, and offline HTML saves), storing every turn, code snippet, and document in a single, fast local database.

Instead of your work getting buried across dozens of browser tabs and chat histories, Chat Context makes all your past conversations instantly searchable, linkable, and exportable.

---

## The Problems It Solves

| Problem | What Usually Happens | How Chat Context Solves It |
| :--- | :--- | :--- |
| **Lost Ideas** | You remember talking about a specific concept weeks ago, but search returns nothing because you don't remember the exact phrasing. | **Hybrid Semantic Search** matches the *meaning* of your question using local AI embeddings, not just keywords. |
| **Virtualization Loss** | Long Gemini chats unload earlier messages to save browser memory. If you save the page, you only get the bottom messages. | **Cumulative Non-Destructive Merging** keeps every message ever seen and only appends new turns. |
| **Scattered Documents** | Canvases, markdown tables, and plans written by AI stay trapped inside the chat UI. | **Living Canvases Engine** automatically extracts canvases into clean Markdown files and pushes them to Git and Google Drive. |
| **Context Switching** | Starting a new chat requires manually re-explaining background context and copying old notes. | **Context Packs** let you tick 2-3 past chats, enter your new goal, and generate a tight prompt excerpt ready to paste. |
| **Platform Lock-In** | Exporting your data is difficult or produces messy files. | **Export Suite** downloads any chat or all 300+ chats at once as clean Markdown, HTML, JSON, or ZIP archives. |

---

## Core Features Breakdown

### 1. Silent, Automatic Live Sync
- Runs inside Google Gemini web tabs via a lightweight Chrome Extension.
- Automatically captures user prompts and model responses as they appear.
- Shows a discreet status indicator at the bottom-right of the page:
  - **`Context`** (Gray): Extension active and ready.
  - **`Syncing...`** (Yellow): Ingesting new messages.
  - **`Synced (N)`** (Green): All turns successfully saved to your local database.
- Completely immune to page Content Security Policy (CSP) because network traffic routes through the extension's background service worker.

### 2. Guaranteed Non-Destructive History
- Built on a strict principle: **Chat data is never deleted.**
- If you scroll to the bottom of a 200-message chat where Gemini's web client unmounts turns 1 through 50 from the DOM, Chat Context does not overwrite your database with the partial view.
- It normalizes incoming turns, aligns them with existing history, and merges new messages onto the end.

### 3. Hybrid Semantic & Full-Text Search Engine
- **Full-Text Keyword Search (SQLite FTS5)**: Finds exact words, filenames, technical symbols, and specific codes instantly.
- **Semantic Meaning Search (Local Vector Embeddings)**: Uses a local MiniLM embedding model to find relevant chunks even when completely different words are used.
- **Search Controls**:
  - **Search Modes**: `Hybrid` (balanced blend), `Semantic` (pure conceptual match), or `Text` (pure exact keyword match).
  - **Grouping Modes**: Group by `Chat` (one clean card per conversation) or by `Paragraph` (individual excerpts).
  - **Sorting**: Sort results by `Relevance`, `Newest First`, or `Oldest First`.
  - **Faceted Filters**: Filter by specific Topic, by Source (Gemini, Antigravity, Claude, ChatGPT), or by mandatory required keywords (`Must contain`).

### 4. In-Page Context Drawer (Alt+C)
- Press **Alt+C** inside Gemini to slide open an offline context drawer directly on top of the web page.
- Search your local knowledge base without opening a new tab or leaving your active work.
- Click **"Inject into prompt"** to insert reference excerpts directly into Gemini's input box with properly formatted citations.

### 5. Living Canvases & Cloud Backup
- When Gemini outputs a Canvas or long-form document, Chat Context automatically pulls the raw markdown out of the DOM.
- Saves the canvas to disk in `chat_context/canvases/<Chat_Name>/<Canvas_Title>.md`.
- Cleans UI artifacts (like stray "Share & Export" buttons) from headers and titles.
- Automatically commits new canvas versions to a local Git repository and syncs them as native Google Docs to Google Drive.

### 6. Context Packs for Prompt Engineering
- Select any combination of past chats using checkboxes in the dashboard.
- Enter an optional question or research goal.
- Chat Context extracts the most relevant paragraphs from those chats and formats a dense, prompt-ready context block:
  ```
  === CONTEXT FROM PREVIOUS RESEARCH ===
  [Chat: Architecture Design - Part 1]
  ...most relevant excerpts...
  ```
- Click **Copy context pack** and paste it directly into a new chat to instantly transfer background knowledge.

### 7. Multi-Format Export Suite
- **Single Chat Export**:
  - **Markdown (`.md`)**: Complete YAML frontmatter, metadata header, attached canvases list, and role timestamps.
  - **Standalone HTML (`.html`)**: Beautiful dark-mode design with KaTeX math rendering, syntax-highlighted code blocks, and print styling (Save to PDF).
  - **JSON (`.json`)**: Raw structured export.
  - **Plain Text (`.txt`)**: Clean text transcript.
  - **ZIP Archive (`.zip`)**: Bundles the chat and all its markdown canvases into a zip file.
- **Bulk Export ("Export All")**:
  - **ZIP by Topic**: Downloads your entire conversation library into organized folders by topic name (`Topic/Chat_Title.md`).
  - **ZIP Flat**: Downloads all chats into a single flat folder.
  - **JSON Bundle**: Consolidated JSON file containing all chats and turns.
  - **Export Selected**: Tick any set of chats and download just those selected items as a ZIP archive.

### 8. 100% Offline & Private
- The server runs on `http://127.0.0.1:8767`.
- The database is a local SQLite file (`data/chats.sqlite`).
- Text embeddings run on your CPU using local ONNX (`fastembed` / `BAAI/bge-small-en-v1.5`).
- No external cloud services or third-party APIs are required to store, search, or export your conversations.

### 9. AI Memory Bank & MCP Server (19 Tools)
- Exposes a JSON-RPC 2.0 MCP server over both stdio (`python -m ctx.mcp_server`) and Streamable HTTP (`http://127.0.0.1:8767/mcp`, optionally tunneled via `ngrok` in `start_chat_context.bat`).
- **O(1) Self-Preload (`get_chat_by_url`) & Turn-1 `URL` Copy**: Resolves a Gemini, Claude, or ChatGPT URL directly to its canonical `chat_id` for instant turn and canvas pre-loading without slow search (with a 1-click `URL` button on the page widget).
- **Bi-Temporal Working Memory & Digests**: `list_recent`, `get_recent_turns`, `get_chat` (`from_end=true` + `offset`), `get_digest` (extractive chat/topic summaries), `save_memory_note`, `update_memory_note`, `supersede_memory_note`, and `list_memory_notes` (`active` / `superseded` / `archived`).
- **Skill Pack (`mcp_skill_pack/`)**: Includes `CONNECT.md` and 4 ready-to-use skills (`chat-context-self-preload`, `chat-context-recall`, `chat-context-memory-bank`, `chat-context-canvas-miner`), packaged into `chat_context_mcp_pack.zip`.

## v2.2.2 Capabilities (Production Search, Cross-AI Skills Library & NotebookLM Gap Discovery)

- **ProductionSearchEngine v2.2 (`ctx/search_engine.py`):** 4-lane intent router (`EXACT_CODE`, `TEMPORAL`, `NAVIGATIONAL_TITLE`, `CONCEPTUAL`), Porter+diacritics FTS5 (`porter unicode61 remove_diacritics 1`), Discourse-Arc BM25+ with SDM proximity, trigram typo rescue, acronym expansion, Mean-Only ABTT `int8` dense funnel, Guard-Band OS-CFAR (`G=45`), GeneralQPP abstention, and `1.8s`-bounded graceful `lexical_only` degradation.
- **High-Speed Carbon-Resonance Topic Matcher (`ctx/topic_matcher.py`):** Vectorized BLAS `BM25FIndex.sym_matrix()`, `O(nnz)` `float32` Bipartite PPR, cached pairwise Jaccard clonal anergy, and query-row Chamfer + centroid CSLS for sub-second `Related` matching without big-project clipping.
- **Cross-AI Skills Library (`ctx/skills_library.py`):** Central skill storage served over MCP (`list_skills`, `get_skill`, `save_skill_to_library`, `sync_skills_to_local_agents`, and `skill://` resources), REST (`/api/skills`), and the Web Dashboard (`🧰 Skills`).
- **NotebookLM Topic Tags & Suggested Missing Sources (`ctx/notebook_suggester.py`):** Automatically extracts a ranked list of topic tags describing what each NotebookLM notebook is about and suggests relevant local Canvases and Chats that are not yet included as sources (`GET /api/notebook/{id}/suggestions`, MCP `suggest_notebook_sources`, and Dashboard `✨ Suggested Sources` tab).
- **100% Surface Parity:** Backend (`ctx/`), MCP server (`ctx/mcp_server.py`), Chrome Extension (`extension/chrome_extension/`), Userscript (`extension/gemini_sync_userscript.js`), and Web Dashboard (`ui/index.html`) all share v2.2.2 parity with zero FastAPI/SQLite deprecation warnings (`lifespan` lifecycle).

## v2.2.3–v2.2.6 Capabilities (PARAGON-HQI Search & Unopened Gemini Artifact Capture)

- **PARAGON-HQI Search Enhancements (`ctx/search_engine.py`, v2.2.6):** Dual-Tier Acoustic-Phonetic Typo Rescue (`phonetic_norm`, `consonant_skeleton`, `damerau_levenshtein`), Exact $O(K)$ $\chi^{(2)}$ Sum-Frequency Intermodulation for multi-concept conjunction, Complementary-Bitmask Adjacent-Turn Bridging (`idx ± 1`), Anti-Burstiness Sublinear BM25 (`burst_ratio > 0.22`), Zero-Norm Safe Mean-Only ABTT whitening, EVT-MDL Shannon-Bit abstention, and 1D Otsu + OS-CFAR spectral-cliff cutoffs.
- **Short-Token Hardening & Request Cancellation (v2.2.4):** Eliminates 12s timeouts on 2-letter tokens, cancels stale in-flight searches with `AbortController` in `background.js`, and adds high-contrast `::selection` highlighting in dark mode.
- **Gemini Task Chat Artifact & Monaco Un-Truncation Capture (v2.2.5):** MAIN-world `gemini_main_hook.js` reads full Monaco `ITextModel` buffers (`model.getValue()`), decodes `jslog` `BardVeMetadataKey` IDs on closed `<immersive-entry-chip>` / `<generated-file>` chips, learns the active `batchexecute` RPC template on first organic open, and captures `<generated-file-senna-preview>` blocks automatically during sync.
- **Search Diagnostics & NotebookLM Caching (v2.2.3):** Tier-0 FTS5 contiguous phrase & `NEAR(..., 8)` rescue, apostrophe-less contraction normalization, hit-centered snippets, `role`/`since` filters, and client-side NotebookLM upload/caching improvements.
---

## v2.3.0 Storage, Geometric Indexing & Working Memory Highlights

- **73%–81% Smaller SQLite Archive (`ctx/storage_codec.py`, `ctx/storage_migrate.py`):** Per-vector symmetric `int8` embeddings (`388 B/vec`, `98.4%` ABTT R@10), optional `196 B/vec` Orthogonal Block-FWHT `int4` residual codec, transparent `zlib-6` message compression, span-pointer chunk deduplication, and 16 KB SQLite page compaction (`python -m ctx.storage_migrate`).
- **4.4× Lower Hot RAM & ~12.6 ms Startup (`ctx/pdx_index.py`):** `IncrementalPDXIndex` (`PDX-LM4`, `74 B/vec`) + `CoarseChunkTree49` (10.7× faster 7×7 coarse chunk router) with atomic `PDX2` sidecar loading.
- **Persistent 7×7×7 Topic Hierarchy & Serendipity Bridges (`ctx/geo_tree.py`, `ctx/geo_graph.py`):** `Expanding777Tree` (`0.042 ms/chat` incremental routing, `95.7%` leaf purity) and `ImprovedGapJumpingGraph` (`PCEC-Givens`, `20/20` planted bridges in `0.07 ms`, multi-bucket Spectral Coherence Gate).
- **SBL-WY-777 Isolated Working Memory & 88.3% KG Pruning (`ctx/memory_guard.py`, `ctx/graph.py`):** 49-room topic isolation (7 active slots/room, 100% cold-project survival), 4-Way Write Gate with symmetric `"Prefer A over B"` contradiction blocking (`0/5` leakage), clamped 7-tier hybrid symplectic clock (100% Q0 retention at 180d), and 4-stage KG pruner (`11.8×` faster PPR).
- **Gemini Task Drive-ID & Skill Card Capture (`extension/chrome_extension/content.js`):** Passively extracts Google Docs/Sheets/Slides/Drive artifact pointers and inline `<action-card>` Skill cards without any UI clicks.

For complete mathematical specifications, binary layouts, REST/MCP APIs, and benchmark tables, see [**06. Storage & Geometry Architecture (v2.3)**](06_STORAGE_AND_GEOMETRY_ARCHITECTURE_V2.3.md).


---

## New in v2.1.0 – v2.10.0 (Current Production Baseline)

### 11. v2.9.7 Optional Auto-Scribe, 10-Client Setup & Rendered Canvases
- **Optional Auto-Scribe (`scribe_content.js`, `/api/scribe/*`)**: Opt-in web & forum text capture (Reddit, X, Facebook, forums) with configurable `minChars`, `captureMode` (`all` vs `posted`), and `ignoredDomains`, synced across the Extension Popup, Sidebar `⚙️` Options, and Dashboard `⚙️ Setup & Tools`.
- **Rendered Canvases & `📦 Files & ZIPs`**: Sandboxed HTML `<iframe>` + Markdown rendering in both the Chrome Sidebar and Dashboard, 2-sided `From chat:` links (`↗ Chat URL` + `🧭 Dashboard`), and `served_files` ZIP/artifact chips in Dashboard chats.
- **10-Client MCP Setup & 8 Local Watchers**: Per-client 1-click Configure/Remove, Manual MCP Config JSON, 8 local AI transcript watchers (Antigravity, Claude Code, Codex CLI, Gemini CLI, Cursor, Windsurf, Cline/Roo Code, LM Studio), and persistent Source Folders.

### 7. 2-Stage SSE Streaming Hybrid Search & PDX-LM4 Geometry
- **Instant Streaming Results (`GET /api/search/stream`)**: Emits instant SQLite FTS5 lexical matches (`stage: "lexical"`) first, then seamlessly swaps in full hybrid/semantic PDX-LM4 results (`stage: "final"`) across both the Web Dashboard and Chrome Side Drawer.
- **4-Lane QPP + Radar OS-CFAR Search**: Combines punctuation-safe FTS5, trigram typo rescue, Mean-Only ABTT vectors, and dynamic alpha fusion with clean out-of-corpus abstention.
- **Compact Geometric Storage**: 74 B/vec PDX-LM4 index (21.9 MB RAM at 246k chunks), `CoarseChunkTree49` (5.58 ms scan), 7x7x7 `Expanding777Tree` (0.042 ms/chat), and symmetric int8 + `zlib-6` + span-pointer compaction (-61.4% disk reduction).

### 8. Expanded Chat Details & Deterministic TBE Unresolved Tracking
- **Expanded Details in Main Dashboard (`GET /api/chat/{id}/details`)**: Every chat now surfaces **Locked Decisions**, **Open Loops** (powered by deterministic To-Be-Evaluated / TBE state resolution that closes out items settled in later turns), **Linked Canvases**, and **Cross-Session Reflection** directly in `ui/index.html`.
- **One-Click Continue Everywhere**: Resume any thread from the main Dashboard, the streamlined **2-Tab Command Center** (`1. Continue & Unresolved` + `2. Diagnostics & Stats`), or directly from Chrome Extension Side Drawer cards (with zero `Alt+Shift+C` or composer-DOM bloat).

### 9. Pack as File (`.md`) & MCP Hub (12 Core Default / 54 Full Tools)
- **Pack as File (`.md`)**: Export token-budgeted context packs directly to downloadable Markdown files via `POST /api/pack/file` with automatic 24-hour cleanup in `data/tmp_packs/`, alongside `POST`/`GET /api/clipboard/pack`, **Copy Full Chat**, and **Copy MCP Pointer**.
- **Cross-AI Skills Library & MCP Hub**: Serves **12 consolidated core tools** by default (`CORE_TOOLS`), or all **54** individual tools via `--full`, `--advanced`, or `CHAT_CONTEXT_MCP_FULL=1` (preserving all 54 legacy tool names as internal aliases), including reusable `SKILL.md` discovery and syncing across Gemini, Claude, Cursor, and Antigravity.

### 10. v2.8.0 Gen-4 Parableic 8-Vertex Engine & Direct-to-File Bulk Exports
- **Gen-4 Parableic 8-Vertex Engine (`ctx/parable_engine.py`)**: Scores `100.00/100` on `eval_gen4.py` and `30/30` on Blind-30 in `0.126 ms` mean latency, resolving modal states (`should` -> `can_be`), leading corrections, coordinated prohibitions, and raw UI chrome before `continue_chat` builds continuation briefs.
- **Bulk Verbatim & `export_prompts` (`get_chat`)**: Fetch multiple `chat_ids` in one call (`mode='bulk'` or `'export_prompts'`), write Markdown/JSON straight to `out_path` with only a compact receipt returned to context, filter `roles` in SQL before `LIMIT`, and filter out spawned subagent threads via `exclude_subagents`.

### 12. v2.9.8 Separate `scribe.sqlite`, Folder Explorer & ZIP-Entry MCP Streaming
- **Separate `scribe.sqlite` (`ctx/db.py`, `ctx/server.py`, `ctx/mcp_server.py`)**: Keeps `chats.sqlite` lean by storing opt-in Auto-Scribe captures in a dedicated `scribe.sqlite` (overridable via `CHAT_CONTEXT_SCRIBE_DB` or `scribe_db_path` in `config.json`) with synchronous FTS5 indexing and unified search/read across `/api/search`, `/api/chat/{cid}`, `/api/chat/{cid}/details`, and MCP `search_chats` / `get_chat`.
- **Dashboard Folder Explorer (`Setup & Tools -> Source Folders & Canvases`)**: Click `📂 Browse` (`GET /api/fs/browse`, `POST /api/fs/pick-folder`) to navigate local drives and folders without typing paths by hand.
- **MCP Continuation & `.zip` Entry Streaming**: `continue_chat` surfaces `served_files`, and `canvases` (`list_files` / `read_file` with `zip_entry`) streams files directly from inside `.zip` archives in configured `allowed_folders`.
- **Verification**: Hardened via a 10-agent senior dev audit with **203/203** automated unit tests passing.

### 13. v2.9.9 Gen-6 Fractal SearchBody & MCP Context-Window Circuit-Breakers
- **Modular Gen-6 Fractal Search (`ctx/fractal_v6/`)**: Pure NumPy + SQLite `FractalInt8Index` (**0.9980 R@10**, **1.35 ms** p50 @ 1M × 384-d, 1 core) and `FractalPDX74Index` (**0.9980 R@10**, **2.31 ms** p50 in **70.6 MB** hot RAM).
- **MCP Context-Window Circuit-Breakers**: Hard character caps and offset pagination across `get_canvas`, `get_chat`, `get_chats_bulk`, `read_file`, and `get_context_pack`.

### 14. v2.10.0 AI-Driven Summaries & General Tags, Safe MCP ZIP Uploads & Verbatim Prompt Exporter
- **AI-Driven Delta Summarization & General Tagging (`canvases`)**: `queue_unsummarized` (with embedded 1-step AI instructions), `save_annotation`, `assign_project`, `list_by_project`, and `get_taxonomy` (`general` preset by default) — zero offline API bills and zero new top-level MCP tools.
- **Live Summary Visibility & Auto-Refresh**: Side Drawer cards display `✓ Summarized` / `○ No summary` badges, `📁` project pills, `#tag` pills, and saved inline summaries, auto-refreshing via `/api/organize/stamp` when an AI writes annotations over MCP. Clicking `✨ Summary` prompts the AI to summarize, tag, and save directly back into SQLite.
- **Safe MCP ZIP Uploads**: `canvases(mode="upload_zip")` validates against zip-slip and archive bombs, stores under `data/mcp_uploads/`, and indexes text previews.
- **Message-Level Verbatim Prompt Exporter**: `get_chat(mode="export_prompts", match_messages_only=True)` filters individual `role="user"` turns (`keyword`/`exact`/`regex`/`semantic`) and returns exact `ask_counts` (`total_matching_prompts`, `unique_chats`, `first_asked`, `last_asked`).

## Late-v2.10.0 Additions (Gen-7 Search, Surgical Canvas Patching, Read-Only Share Keys & Bulk Export Ingestion)
- **Gen-7 Fractal SearchBody (`ctx/fractal_v7/`)**: Default `fractal_v7_pdx74_simd` backend combining Kadanoff-Baker C-SIMD PDX-74 (`pdx_tail_simd.c`), Ion-Channel Organelle gates (`AnisotropyIonGate` + `TombstoneGate`), and VFT Duality Motion chunking.
- **Surgical Canvas Tree Patcher & Live Gemini DOM Bridge (`ctx/canvas_tree.py`, `canvas_patch_bridge.js`)**: Exposes `get_canvas_outline`, `get_canvas_node`, and `patch_canvas_node` (plus compact `canvases` modes) so AIs edit single sections with SHA-256 hash guards instead of rewriting entire Canvases, pushing live updates into Gemini's open `immersive-panel`.
- **Scoped Read-Only Public Share Keys (`ctx/share_keys.py`)**: Generate `ctx_ro_...` keys for read-only `/mcp/readonly`, `/api/public/canvases`, and the `/public` browser viewer with automatic ngrok/tunnel URL detection, canvas allowlists, `file_path` stripping, and 1-click revocation.
- **Unified Multi-Platform Bulk Export Ingestion (`ctx/importers.py`)**: Single-folder or single-file auto-detect ingestion for Google Takeout `.zip`/HTML/JSON, ChatGPT `.zip`/`conversations.json`, Claude exports, CAS, and `.md`/`.txt`, with native OS pickers and zero-dependency stdlib browser uploads.
