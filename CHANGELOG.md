## Unreleased (2026-12-26) — FTS5 Integrity Check & Minimal Guard Patches (seq 138, PID 44896)
- **Integrity Diagnosis (`tests/_diag_fts_check.py`)**: `data/canvases.sqlite :: canvases_fts` **PASS** and `data/scribe.sqlite :: chunks_fts` **PASS** (`VALUES('integrity-check')`). On `data/chats.sqlite`, `VALUES('integrity-check')` blocked with `OperationalError: database is locked` while the server runs; read-only BM25 probes proved **`chunks_fts` is the corrupted index** (`DatabaseError: database disk image is malformed` on `OR`, `AND`, `NEAR`, phrase), while `memory_notes_fts` **PASS** on all 4 probes. Offline rebuild required while server is stopped (do not force-kill).
- **Minimal Guard Patches**:
  - `ctx/search_engine.py`: Widened all 5 FTS5 `MATCH` handlers to catch `(sqlite3.OperationalError, sqlite3.DatabaseError)` and added `_log_fts_error_once()` to log the exact DB path, table, and error once per signature instead of aborting the engine.
  - `ctx/server.py` (`_remote_auth_guard`): Wrapped `call_next(request)` to log `request.method` and `request.url.path` on unhandled exceptions before re-raising.
  - `ctx/server.py` (`ProductionSearchEngine` fallback): Recorded `diagnostics["fallback_from"] = "ProductionSearchEngine"` and `fallback_error` on exception fallback to `_search`.
- **Live Verification (`seq 138`, ckpt `704b106`, PID `44896`)**: `py_compile` passed; restarted cleanly on `http://127.0.0.1:8767`. Live `search_chats('Peek Explorer', k=1, include_text=false)` returned top hit (`score: 0.9625`) via `ProductionSearchEngine` with **zero** `ProductionSearchEngine failed` warnings (one concise `FTS5 MATCH degraded (...chats.sqlite :: chunks_fts): DatabaseError: database disk image is malformed` log fired as expected until offline rebuild runs).

## Unreleased (2026-12-26) — Wave 3 Token-Diet Wrap-Up, Restart & Re-Benchmark (seq 136, PID 47220)
- **Compact-Default Tests (`tests/test_compact_mcp_defaults.py`, `tests/test_project_forum.py`)**: Updated stale assertions for `compact=True` defaults (`compact=False` for full list/board checks; added `{"f", "n"}` assertion). Verified `test_compact_mcp_defaults.py` **5/5 OK** and `test_project_forum.py` **3/3 OK**.
- **Live Restart & Health**: Restarted cleanly (`seq 136`, checkpoint `20856d6`, PID `47220`), `200 OK` on `/api/open-tabs` and `/api/tree?compact=1`. `tools/list` output dropped from `~8,309` to `~5,534` tokens (`-33.4%`).
- **Live Benchmarks (`_meta.est_tokens` / chars)**: `board` `2,390 -> 536 / 2,141`, `list(10)` `1,827 -> 463 / 1,851`, `continue_chat(continue)` `1,753 -> 497 / 1,988`, `list_files` `1,029 -> 527 / 2,108`, `search_chats('Peek Explorer', k=5)` `931 -> 702 / 2,808`, `get_chat(recent_turns, 6)` `990 -> 972 / 3,888`, `idea_and_lineage(radar)` `3,315 -> 3,387 / 13,546` (8/10 orphan canvases have `gdrive-` prefix with `type: "markdown"`, not `type: "gdrive_link"`).
- **Board & Docs**: Marked `#523` `done` on `chat-context/mcp-self-dev`, noted the `gdrive-` orphan observation on `#524`, and updated `HANDOVER.md` (`seq 136`, PID `47220`). Note: `server_console.log` logged `ProductionSearchEngine failed, falling back to _search: database disk image is malformed` during `search_chats`.

## Unreleased (2026-12-26) — Virtual Tab Landscape Closed-Tab Spec & Invariants (ADR #11)
- **Docs (`docs/DESIGN_DECISIONS.md`)**: Added **ADR #11** documenting closed-tab buttons (`↳`, **`Re-open`**, **`💤`** sleeping respawn, **`×`** delete), **`Resurrect (N)`** header terminology (replacing `Sync (N)`), `×` vs `Slay` semantics, scroll preservation, and the live **tab-order** invariant (`t.index` + `onMoved` sync).

## Unreleased (2026-12-26) — Post-seq-133 Follow-Up Fixes, Audit Wraps & Doc Sync
- **`#515` (`ctx/mcp_server.py`)**: Added `manage_tabs` and `handover_to_tab` to `_COMPACT_GROUPS["context_ops"]["actions"]`, preserving the 18-tool compact surface (15 core + 3 routers).
- **`#516` (`extension/chrome_extension/manifest.json`)**: Aligned non-canonical `2.12.01` back to canonical `2.11.8` (live repo `VERSION`, `extension/chrome_extension/manifest.json`, and `mcpb/manifest.json` subsequently bumped to `2.11.9` for release pack; `server.json` remains `2.11.8`).
- **`#507` (`ctx/mcp_server.py`)**: Filtered `gdrive_link` stubs out of `list_canvases` by default with opt-in `include_stubs=False`.
- **`#187` (`ctx/mcp_server.py`)**: Routed 20+ unguarded `int()` casts on tool arguments through `_safe_int()`.
- **`#196` (`ctx/mcp_server.py`)**: Replaced stale `"2.11.6"` fallback in `handle_scoped_jsonrpc` with direct `_read_app_version()`.
- **`#508` (`ctx/server.py`)**: Wrapped `recluster()` under `CHATS_WRITE_LOCK` in `topics_recluster`; confirmed `_TeeStream` lock and `_chunk_index` error-cache preservation.
- **`#517` (`ui/index.html`, `ui/tabs.html`)**: Switched `archiveWindow` to `/api/open-tabs/ghosts/archive-window`, verified `r.ok`/`d.ok` in `restoreHistoryEntry()`, fixed drag selector and `stagedOps` poll reset, fixed closed-tab `null === null` hover bug, pruned `vtl_layout_v2` with quota warning, added `scheduleAutoSave(0)`, debounced `#tm-search`, and rAF-throttled `updateLodRing()`.
- **`#518` (`extension/chrome_extension/background.js`, `artifact_frame.js`)**: Added `sender.id` guards, tracking-param URL sanitization (`_sanitizeUrl()` / `sanitizeArtifactUrl()`), serialized undo stack queue and post-success pushes, `512 KB` artifact / `300`-char title caps, and `console.warn` logging for silent catches.
- **Tests (`tests/test_v2100_arm_and_prompts.py`)**: Verified version-sync and compact-mode fixes (`test_v2100_arm_and_prompts.py` **8/8 OK**, `test_v260_mcp_audit.py` **8/8 OK**, `test_wave2_token_diet.py` **8/8 OK**, `test_audit_fixes_dec25.py` **8/8 OK**).
- **Closed Older Tickets (`chat-context/mcp-self-dev`)**: Marked `#94`, `#158`, `#198`, `#216`, `#225`, `#227`, `#251`, `#252`, `#269`, and `#270` `done`.
- **Docs (`README.md`)**: Updated stale `v2.11.7` / 12-tool wording to `v2.11.8` / **69 full tools** / **18 compact tools** (15 core + 3 routers).

## Unreleased (2026-12-25) — Wave 2 Token-Diet & Bug-Fix Swarm Wrap-Up (seq 133, c6e554a)
- **`ctx/help_guide.py`**: Fixed `max_chars_per_msg` wording slip in `help(topic='reading')` — `recent_turns` defaults to `1200` chars and `0` is opt-in unlimited (backup in `data/backups/`, checkpoint `7d10ed4`).
- **Live Server Restart & Health**: Clean restart `seq 133` (checkpoint `c6e554a`), process `53240` healthy on `http://127.0.0.1:8767`.
- **Live Benchmarks (`_meta.est_tokens` / chars)**: `list_open_tabs()` `24 / 93` (0 open tabs), `memory_notes(board)` `2,963 / 11,852`, `memory_notes(list, limit=10)` `1,839 / 7,356`, `memory_notes(forum, limit=10)` `519 / 2,074`, `local_dev(list_files)` `1,029 / 4,116`, `idea_and_lineage(radar)` `3,287 / 13,145`, `continue_chat(continue)` `1,753 / 7,011`, `continue_chat(digest)` `563 / 2,250`, `search_chats('Peek Explorer', k=5)` `952 / 3,808`, `get_chat(recent_turns, 6)` `990 / 3,960`, `get_context_pack('Peek Explorer')` `136 / 542`, `help('reading')` `364 / 1,454`, `help('overview')` `293 / 1,171`.
- **Board Sync (`chat-context/mcp-self-dev`)**: Marked `#497`–`#506`, `#511`, and `#399` `done`; logged `#515` (P1 compact tool bijection), `#516` (P1 version drift `2.11.8` vs `2.12.01`), `#517` (P1/P2 UI audit), and `#518` (P1/P2 Extension audit) as `todo`.

## Unreleased (2026-12-25) — 10-Way Chat Context Audit Bug Fixes
- **`local_dev(mode='grep_files')` (`ctx/mcp_server.py`)**: Added missing `grep_used` to `nonlocal` inside `_scan_one()` so zoom-mode searches no longer raise `UnboundLocalError`.
- **`local_dev(mode='list_files')` (`ctx/mcp_server.py`)**: Aligned runtime default `limit` (`50` -> `25`) with the declared schema default.
- **`get_chat` (`ctx/mcp_server.py`)**: Honored `offset` (including negative offsets like `-1`) in `_run_bulk_extract` for `match_messages_only=true`; updated `max_chars_per_msg` schema description to document `0=unlimited`.
- **`canvases(mode='audit_cleanup')` (`ctx/mcp_server.py`)**: Honored explicit `include_ids` even when `compact=true` (defaulting to `not compact`) and clarified schema description.
- **`memory_notes(mode='list')` (`ctx/mcp_server.py`)**: Wired `include_done` filter (`LOWER(COALESCE(m.task_status, '')) NOT IN ('done', 'cancelled')` when `include_done=false` and not time-traveling via `at_time`).
- **`search_chats(mode='related')` (`ctx/mcp_server.py`)**: Stripped empty/null keys (`None`, `""`, `[]`, `{}`) in `get_related`, matching `mode='hybrid'`.
- **`get_context_pack` (`ctx/server.py`)**: When both `chat_ids` and `query` are passed and zero excerpts match, emits `[no excerpts matched query ...]` instead of silently dumping a ~3k-token head+tail digest.
- **`help(topic='overview')` (`ctx/help_guide.py`)**: Added required `chat_ids=[...]` to the `get_context_pack` example.
- **Tests (`tests/test_audit_fixes_dec25.py`, `tests/test_continue_v57.py`, `tests/test_v299_fractal_search_v6.py`)**: Added 8 targeted unit tests for all fixes and updated stale expectations for `v57_packet` token-diet gating (`debug=True` / `engine='v57'`) and lowered `get_canvas` (`16000`) / `get_chat` (`16000`) default `max_chars`. Verified **26/26 OK**.
- **Read-Only DB Diagnostic**: All 7 `.sqlite`/`.db` files in `data/` passed `PRAGMA quick_check(10)` (`ok`) and FTS `COUNT(*)` read-only checks.

## Unreleased (2026-12-25) — Compact-Default MCP Token Optimizations & Board Slug Collision Fix
- **`search_chats` (`ctx/mcp_server.py`)**: Strips empty/null keys (`summary`, `tags`, `project_name`, `summarized_at`, `degraded`, `diagnostics`, `offset=0`), drops duplicate `total` (keeps `total_count`), and gates `served_files`/`canvas_titles` (`include_artifacts=false`) and top-level `canvases` (`include_canvases=false`) behind opt-in flags. Keeps `include_text=false` default.
- **`memory_notes(mode='list')` & `_format_tool_result` (`ctx/mcp_server.py`)**: Defaults to ~180-char content previews (`full=true` for untruncated bodies), strips empty/null keys and false `is_superseded`, and removes duplicate top-level `est_tokens` on list responses (`_meta.est_tokens` only).
- **`get_chat(mode='recent_turns')` (`ctx/mcp_server.py`)**: Added `max_chars_per_msg` cap (default `1200`; `0` = unlimited) with `truncated`/`full_chars` metadata so oversized turns don't blow token budgets.
- **`continue_chat(mode='digest')` (`ctx/mcp_server.py`)**: Deduplicates canvases by title (newest kept), caps at 5 items (adds `canvases_total` when truncated), and omits raw `id`/`updated`/`chat_id` unless `include_ids=true`.
- **Board Slug Collision Fix (`ctx/task_board.py`)**: Raised `slugify_board_segment(max_len=20)` default to `48` so `'Chat Context'` (`chat-context`) and `'Chat Context Critiques'` (`chat-context-critiques`) no longer collide and long board names stay readable.
- **Help Guide (`ctx/help_guide.py`)**: Updated `help(topic='reading')` with the new compact-default flags.

## v2.11.8 (2026-12-23) — Public MCP Icon URLs, Lightweight Handshakes & Gemini `@`-Menu Broken-Icon Fix
- **Lightweight MCP `serverInfo.icons` & SEP-2127 Server Card (`ctx/mcp_server.py`, `ctx/server.py`)**: Switched `_get_server_icons()` and `_build_mcp_server_card()` from inline base64 `data:` URIs / tunnel-hosted `/icon.png` paths to public GitHub raw HTTPS URLs (`ui/icon.png` + `ui/icon.svg`), avoiding free-tier `ngrok-free.dev` HTML interstitials and cutting `initialize` responses from `~4,318` tokens to `~248` tokens (~94% smaller).
- **Gemini `@`-Mentions Broken Custom-MCP Icon Fix (`extension/chrome_extension/content.js`)**: Added `patchGeminiChatContextMentionIcons()` to replace Gemini's empty-`src` broken `img.at-mentions-v2-item-icon[src=""]` on the **Chat Context** connector row with a Trusted-Types-safe inline `<svg>` matching `ui/icon.svg` (preserving Angular's `<img>` node, handling DOM recycling, and ignoring self-mutations in `MutationObserver`).
- **Tests & Architecture Docs (`tests/test_mcp_icons_and_init_log.py`, `tests/test_student_share_and_server_card.py`, `docs/DESIGN_DECISIONS.md`, `docs/02_USER_GUIDE.md`, `docs/03_ARCHITECTURE_AND_HOW_IT_WORKS.md`)**: Updated icon/server-card tests, added inline-SVG parity test against `ui/icon.svg`, and documented the empirical Gemini/ChatGPT/Claude custom-MCP icon audit and design decisions (ADR #10).

## v2.11.6 (2026-12-17) — Native Control Panel, Multi-Account Drive Hydration & Git/Folder Pickers
- **Native Desktop Control Panel (`ctx/control_panel.py`)**: Added native desktop Control Panel with live log console, Start/Restart/Stop, ngrok tunnel controls, MCP safety toggles, Git checkpoint/rollback, and clean server + tunnel shutdown on close (`keep_running_var` defaults to `False`).
- **Multi-Account Google Drive Hydration (`ctx/sync_setup_helper.py`, `ctx/ingest.py`, `ctx/server.py`)**: Added `try_hydrate_gdrive_content()` at ingest time and parallelized `hydrate_gdrive_stubs()` across all connected `rclone` Drive accounts, plus UI controls to add, reconnect, or remove extra Drive remotes and detect expired OAuth tokens.
- **Remote Git Repo & Folder Browser (`ctx/sync_setup_helper.py`, `ctx/server.py`, `ui/index.html`)**: Added `🌐 Browse Git` (`/api/sync/git-repos`, `/api/sync/git-tree`) to switch repos, branches, and target subfolders without overwriting unsaved inputs, plus `core.quotepath=false` for UTF-8 folder names.
- **Direct OS Source Folder Picker (`ctx/server.py`, `ui/index.html`)**: `📂 Browse` now opens the native OS folder picker and immediately adds the selected folder (fixing `_validate_safe_dir` restriction on non-home drives like `E:\`).

## [2.9.8] - 2026-12-13
### Added
- **Separate `scribe.sqlite` Database & Unified Search/Read (`ctx/db.py`, `ctx/server.py`, `ctx/mcp_server.py`)**: Isolated Auto-Scribe web captures into a dedicated `scribe.sqlite` database (configurable via `CHAT_CONTEXT_SCRIBE_DB` env var or `scribe_db_path` in `config.json`, defaulting alongside `chats.sqlite`) with synchronous FTS5 chunk indexing (`chunk_messages_with_spans` + `IndexProvenanceGuard`) and transparent unified search/read fallback across `/api/search`, `/api/chat/{cid}`, `/api/chat/{cid}/details`, and MCP `search_chats` / `get_chat`.
- **Dashboard Folder Explorer (`Setup & Tools -> Source Folders & Canvases`)**: Added `📂 Browse` button and inline Folder Explorer (`GET /api/fs/browse`, `POST /api/fs/pick-folder`) with Home, Drives, Up, OS Picker fallback, clickable subdirectory navigation, and one-click `✓ Select This Folder` so users never have to manually type or paste local paths.
- **MCP Continuation File & ZIP Entry Streaming (`ctx/mcp_server.py`)**: `continue_chat` returns `served_files` (`chats.served_files_json`) and `canvases` (`list_files` / `read_file` with `zip_entry`) streams files directly from inside `.zip` archives located in configured `allowed_folders`.
- **10-Agent Senior Dev Codebase Audit**: Added comprehensive 10-report senior engineering audit (`chat_context_10_agent_senior_audit_report.md`) covering backend, storage, MCP, watchers, Dashboard UI, MV3 extension, content scripts, Parable/memory guard, sync/tray/installer, and test suite.
- **Performance & Verification**: Lazy `parable_engine` loading and hot-path optimizations cut `bench_suite.py --full-scale` (500 chats, 10,000 chunks) total runtime by `13.9%` (`835.00 ms -> 719.02 ms`) and Stage 4 search latency by `27.3%` p50 (`17.889 ms -> 13.001 ms`) / `27.7%` p95 (`19.181 ms -> 13.864 ms`). Full suite: **203/203** automated unit tests passing (`tests/test_scribe_separate_db.py` included).

## v2.10.0 (2026-12-14) — AI-Driven Summaries & General Tags, Safe MCP ZIP Uploads, Verbatim Prompt Exporter & Drawer UI Fixes

- **Surgical Canvas Tree Patcher & Live Gemini DOM Bridge (`ctx/canvas_tree.py`, `ctx/mcp_server.py`, `ctx/server.py`, `extension/chrome_extension/canvas_patch_bridge.js`)**: Added `get_canvas_outline`, `get_canvas_node`, and `patch_canvas_node` (59 full MCP tools + compact `canvases` modes `outline`/`get_node`/`patch_node`) plus live Gemini `immersive-panel` Monaco/ProseMirror DOM injection with SHA-256 echo-loop suppression.
- **Scoped Read-Only Public Share Keys (`ctx/share_keys.py`, `/mcp/readonly`, `/api/public/*`, `/public`, `ui/index.html`)**: Create `ctx_ro_...` keys scoped to specific canvases (or Chats/Memory/Skills) with automatic live ngrok/tunnel URL detection (`_resolve_public_base_url`), strict read-only MCP/REST enforcement, local `file_path` stripping, dark-mode `/public` Canvas viewer, and instant revocation.
- **Unified Bulk Multi-Platform Export Ingestion (`ctx/importers.py`, `/api/import/archive`, `/api/import/upload`, `ui/index.html`)**: Added ChatGPT `conversations.json`/`.zip`, Google Takeout `.zip`, and mixed single-folder/single-file auto-detection with native OS folder/file pickers and stdlib `email.parser.BytesParser` multipart upload (no `python-multipart` dependency). Fixed Takeout JSON `_turn_sort_key` and offline `_split_turns_semantic` fallback.
- **Gen-7 Fractal SearchBody (`ctx/fractal_v7/`, `ctx/config.py`)**: Integrated Kadanoff-Baker C-SIMD PDX-74 (`pdx_tail_simd.c`), Ion-Channel Organelle `SearchBody` (`AnisotropyIonGate` + `TombstoneGate`), and VFT Duality Motion Chunker as the default `fractal_v7_pdx74_simd` backend.
- **Side Drawer Routing & Continuation Hygiene (`extension/chrome_extension/content.js`, `ctx/chat_continuation_paragon.py`)**: Routed `↗ View` directly to original AI web chats and `🧭 Dashboard` to `/?chat=<id>`; tightened Locked Decisions and Open Loops filters to drop numbered rubric items, questions, and thought-header recaps (**229/229** unit tests passing).

- **AI-Driven Delta Summarization & General Tagging (`canvases`)**: Added `queue_unsummarized` (with embedded AI workflow instructions), `save_annotation` (single/batch), `assign_project`, `list_by_project`, and `get_taxonomy` (general tags by default, 0 new top-level core MCP tools).
- **Live Summary Visibility & Auto-Refresh**: Side Drawer cards (Canvases, Related, Search) now show `✓ Summarized` / `○ No summary` badges, general tag pills, project pills, inline summaries, and auto-refresh via `/api/organize/stamp` when an AI saves annotations over MCP.
- **Reflective `✨ Summary` Button**: Clicking `✨ Summary` on any Canvas or Chat card instructs the AI to summarize, tag, and save directly back into SQLite via MCP.
- **Safe MCP ZIP Upload**: `canvases(mode="upload_zip")` validates against zip-slip and archive bombs, stores under `data/mcp_uploads/`, and indexes text previews.
- **Message-Level Verbatim Prompt Exporter**: `get_chat(mode="export_prompts", match_messages_only=True)` filters individual user turns (`keyword`/`exact`/`regex`/`semantic`) and returns exact `ask_counts` (`total_matching_prompts`, `unique_chats`, `first_asked`, `last_asked`).
- **Extension UI & DOM Fixes**: Fixed squished vertical Canvas titles in the Side Drawer header, fixed Gemini `immersive-panel` toolbar title capture, and added Claude reading-pane guard.

## v2.9.7 (2026-12-13) — Inline Canvas Viewer Fix, Dashboard Files/ZIPs, Auto-Scribe Sync & 10-Client Setup
- **Trusted-Types-Safe Inline Canvas Viewer (`extension/chrome_extension/content.js`)**: Replaced `innerHTML` assignments in `openInlineCanvasViewer()` / `closeInlineCanvasViewer()` with DOM-node Markdown rendering (`renderMarkdownToDomNodes()`) and Blob-URL fallback for sandboxed HTML `<iframe>` rendering, eliminating blank `0.0k chars` viewer crashes on Gemini Web. Added explicit error/retry guards and hid overlapping search/tab/files bars while the viewer is open.
- **2-Sided `From chat:` Navigation (`extension/chrome_extension/content.js`)**: Canvas cards now show both **`↗ Chat URL`** (direct link to the original conversation) and **`🧭 Dashboard`** (deep-link to the chat & canvas in the local Dashboard).
- **Dashboard `📦 Files & ZIPs` & Pill Layout (`ctx/server.py`, `ui/index.html`, `content.js`)**: `GET /api/chat/{cid}` now returns `served_files`, rendered in the Dashboard chat view as a `📦 Files & ZIPs` chip bar with click-to-copy filenames. Clamped Dashboard Canvas jump-pill widths (`max-width: 240px`) and split `#ctx-files-popup` header controls onto two rows so `✕` and `[All]`/`[ZIPs]` pills never clip.
- **Optional Auto-Scribe Everywhere (`ctx/server.py`, `background.js`, `content.js`, `ui/index.html`, `popup.html`)**: Added `GET`/`POST /api/scribe/settings` so Optional Auto-Scribe (opt-in capture of text from Reddit, X, Facebook, and forums, off by default, guarded against `127.0.0.1` / `localhost` / AI sites) can be configured from the Extension Popup, Sidebar `⚙️` Behavior Options, and Dashboard `⚙️ Setup & Tools` modal.
- **10-Client MCP Auto-Setup & 8 Local Watchers (`ctx/setup_mcp.py`, `ctx/watchers.py`, `ui/index.html`)**: Expanded 1-click MCP setup to Antigravity, Claude Desktop, Claude Code, Cursor, Windsurf, Codex CLI, Gemini CLI, Cline, Roo Code, VS Code Copilot, and LM Studio (plus collapsible Manual MCP Config JSON & per-client Configure/Remove), and expanded local transcript watchers to 8 clients with editable paths, toggles, and persistent Source Folders.

## v2.8.0 (2026-12-12) — Gen-4 Parableic 8-Vertex Engine, Bulk File Exports & 12-Tool Default MCP
- **Gen-4 Parableic 8-Vertex Engine (`ctx/parable_engine.py`, `ctx/chat_continuation_paragon.py`)**: Promoted `g4_agent_07` (`100.00 / 100` on `eval_gen4.py`, `30/30` Blind-30, `100%` Gen-3 `F1–F4`, `100%` Gen-2, `8/8` real traps, `4/4` unedited UI transcripts, `0.126 ms` mean / `0.432 ms` max latency across 83 chats, `0` crashes). Reclassifies `"should"` to `can_be`, cleaves leading corrections, splits coordinated prohibitions, and filters raw UI chrome lines.
- **12-Tool Default MCP Surface (`ctx/mcp_server.py`)**: Replaced the old 13-tool compact mode with a clean **12-tool default (`CORE_TOOLS`)** (`list_recent`, `get_chat`, `get_context_pack`, `search_chats`, `continue_chat`, `canvases`, `memory_notes`, `skills`, `notebook`, `cross_ai_insights`, `idea_and_lineage`, `graph_context`). Pass `--full`, `--advanced`, or `CHAT_CONTEXT_MCP_FULL=1` to expose all **54** individual tools (`TOOLS`). All 54 legacy tool names remain supported as internal aliases in `_call_tool`.
- **Token-Efficient Bulk & Direct-to-File MCP Upgrades (`ctx/mcp_server.py`)**:
  - `get_chat` now supports `mode='single' | 'bulk' | 'export_prompts' | 'recent_turns'`, bulk `chat_ids`, `roles`, `clean=false` / `dedupe_repeated=false` verbatim output, `max_messages_per_chat` (up to `5000`), and `out_path` direct-to-file export returning only a compact receipt.
  - Added SQL-level `LOWER(role) IN (...)` filtering before `LIMIT` so long 1,400+ message threads are never clipped before role selection.
  - Added `exclude_subagents` (default `True` on `export_prompts`, `False` on `bulk`) to keep query-based prompt exports clean of spawned subagent threads.
- **Verification**: `175` automated unit tests passing (`python3 -m unittest discover -s tests -q`).

## v2.7.1 (2026-12-12) — Live Dogfooding Hardening (Gemini Tool Traces, Scale-Invariant Luminescence, Clean Tags)
- **Gemini Glued Tool-Trace & Approval-Card Scrubbing**: Strips Gemini thinking/tool-activity preambles ending in `Complete` (preserving only the real reply after `Complete`), drops inline `Let Gemini use **...**?` confirmation cards, and drops repeated `Always allow Always allow` button-click user turns.
- **Scale-Invariant Optical Thickness (`tau`)**: Normalized per-turn IDF by `default_idf` so luminescence `L = exp(-tau)` retains full contrast on 1,000+ chat databases instead of saturating at `L=0.905`.
- **Stutter-Free `topic_tags` & Clean Titles**: Blocks overlapping bigrams sharing hyphen/underscore sub-tokens (eliminating `mcp server mcp` / `goal-seeking seeking`), strips trailing ` - Google Gemini` / ` - Claude` / ` - ChatGPT` suffixes, and filters stray 1-word UI-pill turns from middle keyframes.

## v2.7.0 (2026-12-12) — Unified Harvest Paragon Continuation Engine
- **Promoted Attempt 10 (Unified Harvest Paragon)** as the default `continue_chat` / `ChatContinuationEngine` in `ctx/chat_continuation_paragon.py` (100.00 / 100 on the 23-chat, 5-platform live scraped corpus; 14.8 ms mean / 35.8 ms max latency vs. 69.28 ms mean / 426.27 ms max baseline; 171 / 171 unit tests passing).
- **6 Harvested Core Mechanisms**:
  1. SQLite-side bounded head+tail pushdown + Z6 BLOB decompression.
  2. 5-platform `PlatformNormalizerRegistry` (Gemini, Claude, ChatGPT, NotebookLM, Antigravity) + O(1) frozenset chrome scrubbing (0% chrome leaks, 0 garbage canvases).
  3. 3-tier O(1) raw-CRC32 + prefix-shingle + 64-bit Charikar SimHash deduplicator with canonical-winner upgrades and `Selection N` sub-turn echo collapse (0% duplicate turns/keyframes).
  4. 4-archetype strictness/budget routing (`ENGINEERING_BUILD`, `RESEARCH_ITERATIVE`, `GENERAL_QA`, `CREATIVE_SHORT`) + deterministic 9-Act `PROPOSED -> CANCELLED / LOCKED` FSM with completion-based open-loop pruning.
  5. 3-field BM25F (Title 3.0x, Rare Entities 2.2x, Body 1.0x) + Guard-Band OS-CFAR abstention + KG shared-entity enrichment (0/5 control bleed, 100% sibling recall).
  6. User-masked Psochic `(upsilon, psi)` velocity radar + 7-plane (`Q1:WHO..Q7:EFFECT`) optical-thickness luminescence heatmap.
- **Hardening Fold-Ins**: Added **CNC-04 (`check_flip_modality`)** modality/commitment guard, **CNC-07 (`is_phatic_utterance`)** phatic filler filter, **CNC-14 (`PRAGMA data_version`)** external-write BM25F cache invalidation, and **`__TOK{i}__` token-preserving profanity masking** (protecting CSS selectors, version decimals, paths, backticks, and ellipses).

## v2.6.2 (2026-12-12) — Unified Auto-Harvest Skills Library & Gemini Skill Card Scraping

- **Automatic Materialization into `skills/` (`ctx/skills_library.py`)**: Added `harvest_all_skills()` and `harvest_from_payload()` so every discovered skill — from `mcp_skill_pack/skills/`, local coding agent folders (`~/.claude/skills`, `~/.gemini/antigravity/skills`, `~/.cursor/skills`), archived YAML `SKILL.md` canvases, scraped Gemini inline Skill Cards, and fenced `SKILL.md` chat blocks — is automatically copied into `<ROOT>/skills/<slug>/SKILL.md` (preserving existing manual edits unless `overwrite=True`).
- **Gemini Skill Card Recognition**: `_scan_archive_db()` and `harvest_from_payload()` now detect scraped Gemini `<action-card>` skill cards (`id LIKE 'skill-card-%'` or `type = 'skill'`), automatically wrapping plain-markdown cards in valid YAML frontmatter (`name` + `description`).
- **Always-On Scraping (`ctx/server.py`, `ctx/mcp_server.py`, `extension/chrome_extension/content.js`)**:
  - Runs `harvest_all_skills()` automatically on server startup and `harvest_from_payload()` on every `/api/ingest/chat` sync.
  - Added `POST /api/skills/harvest` and an optional `harvest=true` flag on `list_skills` (preserving the 52-tool MCP catalog).
  - Chrome extension now tags scraped Gemini `<action-card>` skill cards with `type: 'skill'` and stable title-slug IDs (`skill-card-<slug>`).

## [2.6.1] - 2026-12-11
### Added
- **Archive Skill Miner (`ctx/skills_library.py`)**: `list_skills`, `get_skill`, and `sync_skills_to_local_agents(..., include_archive=True)` now auto-discover bundled `mcp_skill_pack/skills/` and mine valid `SKILL.md` YAML-frontmatter definitions from archived Gemini/Claude/ChatGPT canvases (`canvases_fts`) and fenced assistant chat blocks (`chunks_fts` -> `messages`), decoding compressed BLOBs cleanly and filtering placeholder templates.
- **Oversized-File Banlists (`ctx/cloud_sync.py`)**: Automatic size ceilings for Google Drive (`gdrive.max_file_kb`, default `512` KB — skips oversized canvases and clears them from `_dirty_entries`/`_failed_paths` so they never retry-loop) and Git (`git.max_file_mb`, default `25` MB — auto-appends oversized canvases to `canvases/.gitignore` and unstages them to stay clear of GitHub's 50 MB warning / 100 MB push limit).

### Fixed
- **Unified NotebookLM Sync & `.md` Dropzone Upload (`extension/chrome_extension/content.js`)**: Unified NotebookLM Sources & Studio media RPC capture (`rLM1Ne` + `gArtLc`) directly into normal `Sync Now` / auto-sync, fixed `/u/<N>/notebook/<id>` URL matching, removed the redundant `Scan All` button, and fixed `Upload .md` to walk open Shadow DOM for `input[type="file"]` and target the dashed *"Drag & drop your files to upload"* box instead of the `Upload files` button.
- **Canvas-Sync Startup Loop (`ctx/cloud_sync.py`)**: Cleared `already_synced` and missing files from `_dirty_entries` and persisted state so previously synced canvases stop re-triggering on every restart.
- Fixed Python 3.12+ `SyntaxWarning: invalid escape sequence '\|'` in `ctx/chat_continuation.py:337`.

# Changelog

## [2.6.0] - 2026-12-11
### Added
- **P5 Native System Tray Supervisor (`ctx/tray.py`, `start_tray.pyw`)**: Lean zero-bloat system tray launcher (zero new mandatory pip packages, graceful `--console` fallback) with dynamic `VERSION` loading, live Doctor health badge (green/amber/red dot + tooltip + 60s poll + on-demand check), 1-click Dashboard & Command Center, Workspace switcher submenu, Tunnel toggle (`cloudflared` / `tailscale` / `ngrok` copying compact MCP URLs), bounded uvicorn auto-restart supervisor, and `start_tray.pyw` for zero-terminal-window Windows launches.

### Fixed (10-Agent Full-Stack Audit & Bugfix Sprint)
- **Storage, DB & Index Guard (`ctx/db.py`, `ctx/storage_codec.py`, `ctx/storage_migrate.py`, `ctx/index_guard.py`)**: Added missing indexes on `chats(url)`, `chats(topic_id, updated DESC)`, `chats(updated DESC)`, `chunks(chat_id, idx)`, and `topic_tree_membership`; fixed non-UTF8 decompressed fallback, lone-surrogate handling, non-finite scale/residual int4 sanitization, `id=0` pagination cursor, split-embedding provenance checks, and span-deduped FTS5 rebuilds.
- **Search, PDX & Topic Matcher (`ctx/search_engine.py`, `ctx/fusion_search.py`, `ctx/pdx_index.py`, `ctx/topic_matcher.py`)**: Fixed zlib-compressed and span-reconstructed chunk decoding across all search arms, zero-norm PDX query bias, corrupted `.pdx2` sidecar validation, cross-DB `_ABTT_CACHE` leakage, and FTS5 long/adversarial query caps.
- **Ingest, Importers & Sync (`ctx/ingest.py`, `ctx/importers.py`, `ctx/sync_threeway.py`, `ctx/oplog_sync.py`)**: Fixed conversation ID prefix-collision data loss in alias migration & censoring, stale chunk cleanup on payload updates, 3-way merge missing-base deletion loss, HLC restart monotonicity, and malformed export/JSONL resilience.
- **Memory, KG & Continuation (`ctx/chat_continuation.py`, `ctx/morning_radar.py`, `ctx/memory_guard.py`, `ctx/graph.py`)**: Fixed broken KG shared-entity join in cross-session reflection, compressed canvas/message decoding, UI chrome false loop closures, locked-rule protection in `cascade_delete`, and sentence-ending period tokenization.
- **Packagers, Analytics, Doctor & Workspaces (`ctx/clipboard_packager.py`, `ctx/council_and_lineage.py`, `ctx/prompt_dna_telemetry.py`, `ctx/env_doctor.py`, `ctx/workspace_router.py`)**: Fixed compressed chunk/prompt decoding, `budget <= 0` truncation, XML/Markdown escaping, Antigravity log-noise filtering in Prompt DNA, `run_doctor()` structured counts, and Windows reserved-name / symlink escape prevention.
- **HTTP & MCP Servers (`ctx/server.py`, `ctx/mcp_server.py`)**: Hydrated span-deduped snippets in `/api/search` & `/api/search/stream`, fixed `list_canvases` compressed BLOB truncation, enforced JSON-RPC `-32600`/`-32602` & `isError` responses, and validated required tool params and numeric bounds.
- **Dashboard, Command Center & Chrome Extension (`ui/index.html`, `ctx/visual_drawer.py`, `ui/timeline.html`, `extension/chrome_extension/*`)**: Fixed `SEARCH_STREAM` `findServerBase` `ReferenceError` and added 15s `AbortController` timeouts + disconnect handling in Side Drawer, fixed `/api/pack/file` response key mismatches, added request cancellation/timeouts across UI views, and expanded regression suite to 161 automated tests.

## [2.5.1] - 2026-12-11
### Fixed
- **Canvas Search Timeout Hotfix**: Rewrote `_query_canvases()` (`POST /api/canvases/query` / Chrome Extension Side Drawer) to use `canvases_fts` with `snippet()`, `substr(cv.content, 1, 3000)`, O(1) `length(cv.content) >= 40`, and title-first short-circuiting fallback instead of unindexed full-body `LOWER(cv.content) LIKE '%tok%'` scans and `TRIM()` allocations across thousands of large canvases.
- Replaced full-body `LIKE` zero-hit fallback in `ctx/mcp_server.py:list_canvases` with a fast title-only fallback and bounded `_search_canvases_fts()` content reads to 2,000 chars.
- Added `idx_canvases_updated` index on `canvases(updated DESC)` in `ctx/db.py`.

## [2.5.0] - 2026-12-11 — Lean UI Purge, Expanded Chat Details, Pack-as-File & TBE Unresolved Loops
- **Lean Command Center Workspace:** Purged `Search X-Ray`, `Topic Bursts`, and `Cross-Topic Idea Bridges` from Command Center, consolidating it into a focused 2-tab workspace (`Continue & Unresolved` + `Diagnostics & Stats`).
- **Expanded Chat Details & One-Click Continue (`ui/index.html`, Chrome Side Drawer):** Added Expanded Chat Details (`Locked Decisions`, TBE `Open Loops`, `Linked Canvases`, and `Cross-Session Reflection`) directly inside the main Dashboard (`ui/index.html`), plus a one-click `Continue` button on Chrome Side Drawer cards.
- **Pack as File (`.md`) & Clipboard Pack Fix (`ctx/server.py`):** Fixed `/api/clipboard/pack` HTTP 500 and added `Pack as File (.md)` via `POST /api/pack/file` with automatic 24-hour temp-pack cleanup in `data/tmp_packs/`.
- **Analytics & Multi-AI Council Accuracy:** Fixed Seismograph bulk-import z-score distortion, unified z-score calculations, filtered Antigravity log-noise topics, and eliminated same-platform false positives in `MultiAICouncil`.

## [2.4.3] - 2026-12-11 — 2-Stage Streaming Search & Extension Polish
- **2-Stage SSE Streaming Search (`ctx/server.py`, `background.js`, `content.js`, `ui/index.html`):** Added `GET /api/search/stream` emitting instant SQLite FTS5 lexical matches (`stage: "lexical"`) first, followed seamlessly by the full hybrid/semantic PDX-LM4 results (`stage: "final"`). Wired into both the Chrome Extension Side Drawer (via `SEARCH_STREAM` port with automatic abort on new keystrokes) and the Local Web Dashboard (`AbortController` + progressive rendering).
- **Removed `Alt+Shift+C` (`content.js`, `popup.html`):** Removed the `Alt+Shift+C` header badge, global keydown binding, and popup hint.

## [2.4.2] - 2026-12-11 — Geometric Tree Labeling, VFT Timeline Routes & Benchmark Alignment
- **Geometric Tree Rebuild (`ctx/server.py`):** Wired `_label_tree_nodes(con, tree, chat_ids, vecs)` into `POST /api/geo/rebuild` right after `tree.fit_bulk()` so rebuilt 7x7x7 trees persist contrastive human-readable node labels immediately.
- **VFT Timeline Mounting (`ctx/server.py`):** Mounted `GET /timeline` (`ui/timeline.html`) and `GET /api/vft-timeline` (`build_vft_timeline(con, force_refresh=...)`) so the Vector Field Theory timeline dashboard is directly accessible from the local server.
- **Benchmark Suite Alignment (`tests/eval_bench.py`):** Updated legacy `len(TOOLS) == 45` and `version == "2.0.0"` assertions to validate against live `VERSION` and `len(mcp_server.TOOLS)`.

## [2.4.1] - 2026-12-11 — 10-Agent Security, Stability & Compression Hardening

### Fixed
- **Storage & Compression (`ctx/db.py`, `storage_codec.py`, `storage_migrate.py`, `config.py`):** Fixed external-content FTS5 empty-index checks (`_docsize`), prevented `chunks_fts` rebuild from wiping span-deduped databases, made FTS5 tokenizer migrations atomic with rollback, guarded subnormal/float16-overflow/non-bytes codec edge cases, restored WAL mode in `finally` on `VACUUM` errors, and made `save_config()` atomic.
- **HTTP Server & Security (`ctx/server.py`):** Fixed CORS missing on 401 responses, closed `X-Real-IP`/`Forwarded` reverse-proxy auth bypasses, switched token comparison to `secrets.compare_digest`, blocked path traversal on canvas import/orphan/censor routes, converted uncaught `ValueError`/`KeyError` 500s to 400/404, fixed ABTT query centering in `_search`, and fixed compressed-message `TypeError` in `/api/chunk/{id}`.
- **MCP & Native Host (`ctx/mcp_server.py`, `setup_mcp.py`, `native_host.py`, `hooks_cli.py`):** Redirected `sys.stdout` to `sys.stderr` during stdio JSON-RPC to prevent stdout framing corruption, fixed missing `Path` import in `reconcile_canvas_threeway`, added MCP `ping` & schema alignment, added `configure_all` alias, and hardened Windows binary stdio & subprocess inheritance.
- **Search, PDX, KG & Memory Guard (`search_engine.py`, `fusion_search.py`, `pdx_index.py`, `embed.py`, `index_guard.py`, `topic_matcher.py`, `geo_tree.py`, `geo_graph.py`, `graph.py`, `topics.py`, `memory_guard.py`):** Eliminated NaN cascades in ABTT/PDX/cosine scoring, fixed small-corpus CSLS crash (`n <= 5`), prevented post-reload tree leaf orphaning, fixed SQLite `GROUP BY` bare-column nondeterminism in `graph_context`, and fixed expired-note & unrelated `"on"`/`"off"` / `"sql"`/`"nosql"` false conflicts in `MemoryGuard`.
- **Ingest, Export, Sync & Command Center (`ingest.py`, `importers.py`, `export.py`, `sync_threeway.py`, `cloud_sync.py`, `oplog_sync.py`, `watchers.py`, `baton_handoff.py`, `chat_continuation.py`, `clipboard_packager.py`, `council_and_lineage.py`, `morning_radar.py`, `insights.py`, `env_doctor.py`, `visual_drawer.py`, `timeline.py`):** Blocked ZIP-slip/path traversal and Windows reserved filenames, fixed alias merge duplication & `started` overwrite, fixed `three_way_merge` insertion overlap, added `decompress_text()` across all Command Center/Radar/Timeline modules, fixed XSS `javascript:` URLs, broken `? Guide`, broken Canvas Preview, and broken Doctor `Run Auto-Fix` (`dry_run=false`).
- **Chrome Extension & Dashboard (`content.js`, `gemini_main_hook.js`, `artifact_frame.js`, `background.js`, `popup.js`, `ui/index.html`, `ui/timeline.html`):** Fixed Trusted Types `innerHTML` crash on Gemini/NotebookLM Side Drawer search, cleared cross-chat canvas/artifact leakage on SPA route changes, fixed broken NotebookLM Source Pack export & `#ws-filter`, added `safeHttpUrl()` XSS guards & clipboard fallbacks, and cleared stale `chrome.storage.session` port caches on offline/restart.

## [2.4.0] - 2026-12-11 — Lean Cleanup Release (Zero Composer Bloat)

### Removed
- **Stripped Passive Whisper Tray, `[[` Concept Autocomplete, and Concept Dossier Injection:** Removed ~630 lines of composer DOM listeners, floating trays, `contenteditable` text-replacement hacks, and Drawer/Popup toggle clutter from `extension/chrome_extension/content.js`, `background.js`, `popup.html`, and `popup.js`.
- **Removed Recall HTTP Endpoints:** Removed `/api/recall/whisper`, `/api/recall/autocomplete`, and `/api/recall/dossier` from `ctx/server.py` so the local server stays lean and focused on capture, search, canvases, and MCP.

### Added
- **Dashboard One-Click Full-Chat & MCP Pointer Copy (`ui/index.html`):** Added **📋 Copy Full Chat** (copies the entire conversation + attached canvases as clean Markdown for non-MCP web chats) and **🔗 Copy MCP Pointer** (copies a 1-line `get_chat` reference for MCP-enabled AIs).

All notable changes to **Chat Context** are documented in this file.

## [2.3.5] - 2026-12-11
### Fixed & Upgraded — `/api/search` 500 Fix & `[[` Full Concept Dossier Puller
- **Fixed `/api/search` 500 `ValueError: not enough values to unpack (expected 5, got 4)`** (`ctx/server.py:2237`): fixed legacy 4-tuple `_chunk_index` cache reset to a 5-tuple and made `_get_chunk_index` defensively unpack 4- or 5-tuples.
- **Upgraded `[[concept` into a Full Concept Dossier & Lineage Puller** (`ctx/fast_recall.py`, `ctx/server.py`, `extension/chrome_extension/background.js`, `content.js`):
  - Added `POST`/`GET /api/recall/dossier` (`FastRecallService.build_concept_dossier()`) gathering all related **Pinned Decisions**, **Key Canvases & Specs**, and **Chronological Origin & Evolution Across Chats** (sorted oldest → newest with dates, message counts, `chat_id`/`canvas_id` pointers, and multi-paragraph excerpts).
  - Added **📦 Pull Full Dossier** and **🔎 Drawer** buttons right in the `[[` tray.
  - Fixed `contenteditable` `[[query` replacement using a DOM `TreeWalker` so split text nodes never concatenate onto the injected text.
  - Defaulted **Passive Whisper** to **OFF** (opt-in via toolbar popup or drawer header) so it stays completely quiet unless explicitly enabled.

## [2.3.4] - 2026-12-11
### Fixed — Whisper Signal Quality, Concept Autocomplete Real Definitions & Media-Safe Docking
- **Eliminated noisy single-word recall & meta-index pollution** (`ctx/fast_recall.py`): expanded conversational/meta-chat stopwords (`chat`, `app`, `talk`, `lets`, `test`, etc.), switched FTS5 recall to try `AND`-conjunction first with a multi-keyword coverage gate, penalized `"CHAT LIST"` / `"Chats Index"` directory canvases by 0.25x, and added a confidence floor so casual messages stay completely silent.
- **Overhauled `[[` Concept Autocomplete** (`ctx/fast_recall.py`): added indexed `topics` cluster search, global normalized title deduplication across all sources (eliminating duplicate canvas+symbol cards), replaced hollow `"Tracked symbol in your local knowledge graph."` boilerplate with real FTS-resolved definitions/excerpts (skipping empty orphan nodes), and replaced slow `OR` join on `kg_edges` with indexed subqueries + `substr()` canvas reads.
- **Fixed Whisper Tray blocking attached media/images** (`extension/chrome_extension/content.js`): `getComposerAnchorRect()` now walks up to the outer composer shell containing attached image/file strips and docks strictly above it with 14px clearance and viewport height capping.

## [2.3.3] - 2026-12-10
### Fixed & Added — Extension Toolbar Popup, Live Whisper Controls & Dashboard Link
- **Fixed dead `Dashboard ↗` button** in the side drawer header (`extension/chrome_extension/content.js`): now dynamically resolves the live local server URL and opens the Dashboard tab via `background.js` `OPEN_DASHBOARD`.
- **Added dark-mode Chrome Extension Toolbar Popup** (`extension/chrome_extension/popup.html` + `popup.js`, registered via `default_popup` in `manifest.json`) with live local server status (`Online :8767` / `Offline`), 1-click **Open Dashboard ↗**, **Command Center ↗**, and **Side Drawer** buttons, plus live synced toggle switches for **Passive Whisper Tray**, **IDE Concept Autocomplete (`[[` / `Ctrl+Space`)**, and **Auto-Sync Chats**.
- **Added `⚡ Whisper: ON/OFF` quick toggle** directly in the side drawer header, synced live across all open Gemini, Claude, and ChatGPT tabs via `chrome.storage.local` + `chrome.storage.onChanged`.

## [2.3.2] — 2026-12-11
### Composer-Docked 3-Card Whisper Tray & IDE Concept Autocomplete (`[[` / `Ctrl+Space`)
- **IDE Concept Autocomplete (`ctx/fast_recall.py`, `ctx/server.py`, `extension/chrome_extension/content.js`, `background.js`)**:
  - Added `FastRecallService.autocomplete_concepts()` and `GET`/`POST /api/recall/autocomplete` querying active/locked `memory_notes`, `term_aliases` acronyms, `kg_nodes` entities, `canvases`, and `chats` in `< 5 ms`.
  - Typing `[[query` or pressing `Ctrl+Space` inside Gemini, Claude, or ChatGPT opens a caret/composer-docked autocomplete tray (`↑`/`↓` navigate, `Tab`/`Enter` insert inline concept/rule, `Shift+Enter` inject full context block, `Esc` dismiss).
- **Composer-Docked 3-Card Whisper Tray & Conflict Radar**:
  - Replaced the old floating bottom-right Whisper pill with the sleek 3-card composer-docked tray (`Memory Note`, `Canvas`, `Chat` cards + live latency badge + clickable individual card inject + `Mute Chat`).
  - Wired `PolarityAnalyzer` into `render_whisper_snippet()` so drafts contradicting a locked rule surface an amber `⚠ Conflict` card.
  - Added calm passive gating (850 ms debounce, ≥ 20 chars, skips pasted code/URLs > 500 chars) and per-chat mute.

## [2.3.1] — 2026-12-11
### Hotfix: Transparent Decompression for `--compress-messages` Archives
- **`ctx/db.py` (`DecompressingRow`)**: Replaced `sqlite3.Row` in `connect()` with a drop-in `DecompressingRow` factory that transparently decompresses `Z6\x00\x01` zlib-compressed text BLOBs back into UTF-8 `str` across every REST endpoint, MCP tool, exporter, and analytics module (fixes `HTTP 500` on `GET /api/chat/{cid}` when `--compress-messages` is enabled).
- **`ctx/mcp_server.py`**: Replaced SQL `substr(m.text, 1, 180)` in `list_recent` with Python slicing after transparent decompression so compressed message BLOBs are never truncated mid-stream.
- **`ctx/server.py`**: Added `reconstruct_chunks()` fallback in `GET /api/chunk/{chunk_id}` when `--dedup-chunks` cleared `chunks.text`.
- **`ctx/storage_migrate.py`**: Fixed `_prune_kg()` summary counter to report `before_edges - after_edges` instead of `0`.

## [2.3.0] — 2026-12-11
### Storage Compaction, Geometric Indexing, SBL-WY-777 Working Memory & Gemini Task Drive-ID Capture
- **Storage Codec & Compaction Engine (`ctx/storage_codec.py`, `ctx/storage_migrate.py`, `ctx/embed.py`)**:
  - Replaced fixed `* 127.0` int8 quantization with **per-vector symmetric `int8` (`int8_sym_v1`, 388 B/vec)** — lifting ABTT Recall@10 from `84.3%` to `98.4%` (`100.0%` NDCG@10) while cutting chunk embedding storage 3.9× (`356.8 MB → 91.1 MB`), with transparent multi-format decoding (`388B`, `386B`, `1536B`, `768B`, `384B`).
  - Added the **Explorer Gem Orthogonal Block-FWHT (`3×128`) + Packed Int4 Residual Codec** (`196 B/vec`, zero PCA matrix, `97.1%` R@10 / `100.0%` R10@50, `7.8×` smaller).
  - Added transparent `zlib-6` message compression (`TEXT_ZLIB_MAGIC = b"Z6\x00\x01"`) and lossless span-pointer chunk deduplication (`m_start, c_start, m_end, c_end` + `reconstruct_chunks()`).
  - Added `optimize_database()` and `python -m ctx.storage_migrate` CLI supporting 16 KB SQLite page compaction (`PRAGMA page_size = 16384` + `VACUUM`, eliminating ~398 MB of 4 KB page-packing slack), `chunk_embeddings` table splitting, FTS5 `optimize` (keeping `detail=full`), and 4-stage KG pruning — projecting **1,707.9 MB → ~330–460 MB (-73% to -81%)**.
- **Incremental `PDX-LM4` Vector Index & `CoarseChunkTree49` (`ctx/pdx_index.py`, `ctx/search_engine.py`, `ctx/fusion_search.py`)**:
  - Built 74-byte/vec `IncrementalPDXIndex` (`64d` 4-bit Lloyd-Max head + `320d` 1-bit tail + `float16` scale) with `(32, 256)` & `(40, 256)` Byte-LUT scoring, Stage-3 on-disk exact rerank, 256-vector strided QPP/OS-CFAR background sampling, incremental `add_batch`, O(1) tombstones, and binary `PDX2` sidecar persistence (`data/chunks.pdx`): cuts 246k-chunk hot RAM **96.5 → 21.9 MB**, cold startup **>2.5s → 12.6 ms**, and query time **61.9 → 31.9 ms** while lifting R@10 to **91.1%**.
  - Added `CoarseChunkTree49` (2-level 7×7 spherical k-means coarse router) cutting 246k `int8` scans **10.7×** (`59.9 → 5.58 ms`).
- **Persistent Expanding 7×7×7 Topic Tree & `PCEC-Givens` Gap-Jumping Graph (`ctx/geo_tree.py`, `ctx/geo_graph.py`, `ctx/topics.py`, `ctx/notebook_capsule.py`, `ctx/topic_matcher.py`)**:
  - Implemented `Expanding777Tree` with adaptive branching (`fit_bulk` + `0.042 ms/chat` `add_incremental`, `95.7%` leaf purity, `740 KB` SQLite) and contrastive depth-1/2/3 labels.
  - Implemented `ImprovedGapJumpingGraph` (`PCEC-Givens`) using exact chunked BLAS matmuls (`max_degree=24`: 16 `knn` + 4 cross-island `bridge` + 4 `shortcut`), weakest-`knn` eviction, and a **Multi-Bucket Spectral Coherence Gate** (`2/2` interleaved bursts wired, `0` noise false triggers).
  - Upgraded `SerendipityEngine` to query persisted `bridge` edges with top-50 scoped KG checks (**0/20 → 20/20** planted bridges in **0.07 ms**) and wired `+1.6` 1-hop `shortcut` boosts into `topic_matcher.py`.
- **SBL-WY-777 Working Memory & 4-Stage KG Pruner (`ctx/memory_guard.py`, `ctx/graph.py`, `ctx/fast_recall.py`, `ctx/baton_handoff.py`, `ctx/morning_radar.py`)**:
  - Added entity hygiene, aggregate-before-upsert `index_chat_graph`, coherence-gated `record_co_retrieval`, and 4-stage `prune_kg_edges()` cutting KG edges **669k → 78k (-88.3%)**, 2-hop latency **6.3×**, and `ppr_rank()` **11.8×** while reserving ≥2 edges per topic room.
  - Fixed `PolarityAnalyzer` symmetric `"Prefer A over B"` inversion (**5/5 → 0/5** contradiction leakage), added 49-room isolation (`max 7` active slots/room, **100%** cold-project survival under 250-note floods), 4-Way Write Gate in MCP `save_memory_note`, strictly monotonic clamped 7-tier hybrid symplectic clock (`hybrid_recency`, **100%** Q0 retention at 180d, zero day-55 zombie wrap-around), tiered `active → l3_archived` recall/handoff, and `max 2/room` `OpenLoopExtractor` cap.
- **Schema, REST API, MCP & Chrome Extension (`ctx/db.py`, `ctx/server.py`, `ctx/mcp_server.py`, `extension/chrome_extension/content.js`)**:
  - Added idempotent `apply_v230_schema()`, 4 REST endpoints (`GET /api/storage/stats`, `POST /api/storage/optimize`, `GET /api/topics/tree`, `POST /api/geo/rebuild`), and 2 MCP tools (`get_topic_tree`, `get_storage_stats`).
  - Added passive **Google Workspace / Drive Artifact Pointer** (`docs.google.com`/`drive.google.com` Drive ID extraction) and **Inline Skill Card (`<action-card>`)** capture in `content.js`.
  - Expanded automated test coverage from 10 to **47 passing `unittest` tests** (`test_storage_v23.py`, `test_pdx_index_v23.py`, `test_geo_tree_graph_v23.py`, `test_memory_kg_v23.py`, `test_command_center_contracts.py`).

## [2.2.6] — 2026-12-11
### Upgraded (PARAGON-HQI Search Engine Enhancements)
- **Dual-Tier Acoustic-Phonetic Typo Rescue**: Added `phonetic_norm`, `consonant_skeleton`, and `damerau_levenshtein` to `ctx/search_engine.py` so phonetic and jargon misspellings (`katafatic` → `kataphatic`, `fronisis` → `phronesis`, `isomorf` → `isomorph`) resolve reliably alongside trigram matching.
- **Exact $O(K)$ $\chi^{(2)}$ Sum-Frequency Intermodulation**: Added vectorized nonlinear multi-concept conjunction scoring in Stage-2 lexical ranking so single-term distractors cannot outrank true multi-concept matches.
- **Complementary-Bitmask Adjacent-Turn Bridge**: Boosts adjacent turns (`idx ± 1`) in the same chat strictly when the neighbor unlocks a missing query concept bit (`(nb_mask & ~c_mask) != 0`), recovering split-turn concepts with zero neighbor hijacking.
- **Anti-Burstiness Sublinear BM25**: Dampens high-repetition single-term burst chunks (`burst_ratio > 0.22`) during lexical scoring.
- **Zero-Norm Safe ABTT Whitening + EVT-MDL Shannon-Bit Barrier + 1D Otsu Spectral-Cliff Cutoff**: Prevents `-mu` ghost vectors on zero-norm query embeddings, adds corpus-scaled Shannon-bit abstention (`I_bits = z^2 / (2 ln 2)`) for zero-lexical dense queries, and combines OS-CFAR with plateau-guarded 1D Otsu cliff detection.
- **MCP Server Fix**: Removed redundant local `canonicalize_chat_ref` import in `ctx/mcp_server.py` that caused `UnboundLocalError` in `get_chat_by_url`.

## [2.2.5] — 2026-12-11

### Gemini Task Chat Unopened Artifact & Monaco Un-Truncation Capture
- **MAIN-World Hook (`gemini_main_hook.js`)**: Runs at `document_start` in `world: "MAIN"` on `gemini.google.com` to bypass CSP cleanly with zero UI buttons or foreground flicker.
- **Monaco Buffer Un-Truncation**: Reads `window.monaco.editor.getModels()` by `data-uri` (`model.getValue()`) instead of scraping virtualized `.view-lines` DOM text, eliminating the ~760-char code canvas cutoff.
- **Passive Sniffer + Learn-Once `batchexecute` Replay**: Captures live-streamed payloads via `res.clone()`, decodes `jslog` `BardVeMetadataKey` IDs on closed `<immersive-entry-chip>` and `<generated-file>` chips, learns the active Boq build's RPC template on first organic open, and replays throttled same-origin fetches (`SNlM0e` + `eptZe`) to hydrate unopened docs automatically during normal sync.
- **Generated File Preview & Downloads Side-Channel**: Extracts open `<generated-file-senna-preview>` artifacts directly into canvases, adds an opt-in zero-disk Blob trap for Backfill, and passively logs completed Gemini downloads in `background.js`.

## [2.2.4] — 2026-12-11
### Short-Token Timeout Fix, Request Cancellation & Visible Selection Highlight
- **Short-Token FTS5 & Title Scan Hardening (`ctx/search_engine.py`):** Prevented 12s timeouts on queries containing 2-letter tokens (like `ts===tbe`) by skipping the expensive Tier-2 `OR` + `ORDER BY bm25` posting scan when Tier-0/Tier-1 already return `>= 40` candidates, excluding 2-char tokens from fallback `OR` scans when longer tokens exist, and switching short-token (`<= 3` chars) title matching from raw substring (`"ts" in title`) to word-boundary regex.
- **Supersede In-Flight Searches (`extension/chrome_extension/background.js`):** Added an `AbortController` per active `SEARCH_CHATS` request so typing in the search bar cancels stale in-flight queries instead of piling up overlapping server calls.
- **High-Contrast Text Selection (`extension/chrome_extension/content.js`, `ui/index.html`):** Added explicit `::selection` CSS (`#2563eb` background, `#ffffff` text) so highlighted text inside the dark-mode search bar and drawer is clearly visible.

## [2.2.3] — 2026-12-11
### Search Diagnostics, NotebookLM Upload & Client-Side Caching
- **Search Engine (`ctx/search_engine.py`, `ctx/server.py`, `ctx/mcp_server.py`):** Preserved numeric tokens (`3-4`) in `tokenize_clean()`, added apostrophe-less contraction normalization (`dont`, `cant`, `wont`, etc.), added Tier-0 FTS5 contiguous phrase & `NEAR(..., 8)` rescue, raised per-chat chunk shortlist cap to `8`, added `phrase_bonus` in Stage-2 scoring, normalized `mode="exact"` scores to `(0, 1.0]`, added a dedicated `mode="semantic"` branch, prevented QPP abstention on phrase/high-coverage hits, added hit-centered snippets (`_centered_snippet()`), and wired `role` (`user`/`assistant`) + `since` time filters.
- **NotebookLM Source Upload (`extension/chrome_extension/content.js`, `ctx/server.py`):** Replaced the paste-text modal hack with direct `.md` file upload (`pushFileToNotebookLM`) and filtered NotebookLM UI-chrome junk canvases.
- **Client-Side Sort & Tab Caching (`extension/chrome_extension/content.js`, `ui/index.html`):** Added in-memory `Relevance` ↔ `Recent` sorting, 30-entry `searchResultCache` / `uiSearchCache`, client-side `Min match` slider filtering, word-boundary query highlighting (`highlightQueryTermsHtml()`), `Role` (`All`/`Me`/`AI`) & `Weak` toggles, and cached `Related`, `Canvases`, and `Topics` tabs so switching tabs or sorting never discards loaded results.

## [2.2.2] — 2026-12-10
- **Timeout & Concurrency Hardening:** Fixed 12s search/related timeouts by keying `ProductionSearchEngine` caches by SQLite DB path (eliminating per-GET `term_aliases` write locks and 10k-chunk `LIKE` scans), precomputing Mean-Only ABTT `int8` matrices per `rev`, bounding live ONNX query embedding (`1.8s` -> `lexical_only`), vectorizing `ctx/topic_matcher.py` (`_compute_clonal_anergy` + `BM25FIndex.sym_matrix` + `O(nnz)` Bipartite PPR, cutting 180-chat diverse ranking from `10.96s` to `1.29s`), moving `/api/skills` routes above `__main__`, and switching `background.js` to parallel port probing + `350ms` `chrome.storage` timeouts.
- **NotebookLM Topic Tags & Suggested Missing Sources:** Added `ctx/notebook_suggester.py`, `GET /api/notebook/{cid}/suggestions`, MCP tool `suggest_notebook_sources`, and the Web Dashboard **🏷️ Topics** bar + **✨ Suggested Sources** tab.
- **Web Dashboard (`ui/index.html`) 100% Parity:** Added `{results, total_count, offset, degraded}` response unwrapping, `lexical_only` degraded banner, `Show Weak Matches` toggle, `Load More` pagination, and the `🧰 Skills` library viewer.
### Zero Deprecations, Full Parity & Documentation
- **Full Version Parity (`2.2.2`)**: Synced version numbers across `VERSION`, `ctx/server.py`, `ctx/mcp_server.py`, `mcpb/manifest.json`, `extension/chrome_extension/manifest.json`, and `extension/gemini_sync_userscript.js`.
- **Userscript Parity (`extension/gemini_sync_userscript.js`)**: Brought the Tampermonkey/Violentmonkey userscript up to v2.2 parity with `background.js` — added 45-second `baseUrl` health caching, 12-second request timeout, optional `Authorization: Bearer <token>` support via `GM_getValue('chat_context_api_token')`, and truthful badge error reporting (`Timeout` vs `HTTP 401/500` vs `Offline`) without triggering an 8-port rescan on timeouts.
- **Maintained Changelog**: Added `CHANGELOG.md` documenting the full release progression from v1.7.0 through v2.2.2.

- **Modern FastAPI Lifespan (`ctx/server.py`)**: Replaced deprecated `@app.on_event("startup")` with `@asynccontextmanager async def _lifespan(app: FastAPI)` and verified zero `DeprecationWarning`s across all `ctx/` modules (`python3 -W error::DeprecationWarning:ctx`).
- **Comprehensive v2.2 Docs**: Added `docs/05_SEARCH_AND_SKILLS_ARCHITECTURE_V2.2.md` and updated `README.md`, `docs/03_ARCHITECTURE_AND_HOW_IT_WORKS.md`, and `mcp_skill_pack/CONNECT.md`.

## [2.2.1] — 2026-12-10
### Central Cross-AI Skills Library
- **New `ctx/skills_library.py`**: Stores reusable `SKILL.md` files (and bundled scripts/references) in `skills/<slug>/SKILL.md` and optionally discovers local `~/.claude/skills`, `~/.gemini/antigravity/skills`, and `~/.cursor/skills`.
- **MCP Skills Tools & Resources (`ctx/mcp_server.py`)**: Added `list_skills`, `get_skill` (returns verbatim `SKILL.md` + `install_hint` for zero copy-paste installs), `save_skill_to_library`, `sync_skills_to_local_agents`, compact-mode `context_ops` support, and native MCP `resources/list` + `resources/read` (`skill://<slug>`).
- **REST Endpoints (`ctx/server.py`)**: Added `GET /api/skills`, `GET /api/skills/{name}`, and `POST /api/skills`.

## [2.2.0] — 2026-12-10
### Dialectical Search & Retrieval Engine Upgrade (Pass 2)
- **New `ctx/search_engine.py` (`ProductionSearchEngine`)**:
  - Pre-index `[Prior Context — Chat Context]` and UI-chrome stripping, DOM-glued contraction expansion (`folderI've` -> `folder I have`, preserving CamelCase like `FastMCP`), and soft damping for conversational openers (`oh right`) and workflow tokens (`2.1`, `research`, `agents`).
  - Dual-tokenizer FTS5 (`porter unicode61 remove_diacritics 1`) + automatic legacy `tokenchars` migration in `ctx/db.py` (fixing sentence-final period/colon misses like `"hegemony construction."`).
  - Character-trigram + bounded Levenshtein (`<= 2`) typo rescue, BM25+ + Sequential Dependence Model (SDM) phrase/proximity scoring, and offline-mined parenthetical acronym expansion (`term_aliases` table).
  - **Mean-Only ABTT (`pc_weight=0.0`)** + `int8` oversampling funnel (avoiding the `PC1` big-project erasure trap) with un-embedded chunk (`emb IS NULL`) passthrough in both Exact and Hybrid modes.
  - Deterministic 4-Lane Intent Router (`NAVIGATIONAL_TITLE`, `EXACT_CODE`, `TEMPORAL`, `CONCEPTUAL`), smooth `log1p` QPP Dynamic Alpha fusion, intent-gated ACT-R power-law recency, Guard-Band OS-CFAR (`G=45`) dynamic sizing, and coverage-guarded GeneralQPP out-of-corpus abstention.
  - Graceful lexical-only degradation (`HTTP 200` + `"degraded": "lexical_only"`) if `embed_query()` fails or the embedding matrix is empty.
- **Anti-Clipping Related Matcher (`ctx/topic_matcher.py`)**: Fixed 20–40 chat project clipping (6–10 results -> 29/29 in 30-chat benchmark, `Solo FP = 0`) via score-ranked 180-candidate shortlist, global corpus DF, Mean-Only ABTT, Guard-Band OS-CFAR, and full hygiene preprocessing.
- **Backend & MCP Fixes (`ctx/server.py`, `ctx/embed.py`, `ctx/fusion_search.py`, `ctx/fast_recall.py`, `ctx/mcp_server.py`)**:
  - Raised `MODEL_IDLE_SECONDS` from `60s` to `900s` and removed forced `unload_model()` after `_run_once()`.
  - Single-flight `_chunks_lock` + vectorized `np.frombuffer` chunk index rebuild + `abtt_mean` cache; routed canvas search through `canvases_fts`.
  - Fixed `fusion_search.py` `[:limit]` slicing, workspace + bi-temporal `valid_to`/`expired_at` filtering in `_arm_graph_1hop`, and Mean-Only ABTT dense scoring.
  - Fixed `mcp_server.py` `explain_retrieval` to pass `query_vec` (restoring the Dense Vector arm over MCP), persisted `FastRecallService` as a singleton, added `search_chats` pagination & `include_text=False` snippet diet, fixed `list_canvases` strict-AND fallback, and updated `audit_index_provenance` default model to `BAAI/bge-small-en-v1.5`.
- **Chrome Extension UX (`extension/chrome_extension/content.js`, `background.js`)**:
  - Replaced hardcoded `Search error (server offline)` with truthful HTTP/timeout/auth diagnostics; added 45s `baseUrl` cache, `AbortError` timeout guard, optional Bearer auth, `searchSeq` race guard, 300ms debounce + instant `Enter`, lexical-only notice, XSS-safe `<mark>` snippet highlighting, Chunk `&chunk=<idx>` deep-linking, `Load More` pagination, and Related `Show Weak Matches` toggle.

## [2.1.0] — 2026-12-10
### Topic Matching Discovery Lab (Pass 1)
- Added `ctx/topic_matcher.py` replacing naive cosine similarity with multi-view BM25F + Anchor/Medoid Chamfer + Bipartite PPR + Thymic Clonal Anergy false-friend damping.
- Added `tests/test_topic_matcher_v21.py` SQLite integration suite (`P@K=1.0`, `Solo FP=0`).
- Disabled Whisper pill by default and preserved existing `data/api_token.txt` on release extraction.

## [2.0.0] — 2026-12-09
### Command Center & Memory Suite
- Launched 4-tab zero-CDN Command Center (`ctx/visual_drawer.py`), 4-Arm Hybrid Search X-Ray (`ctx/fusion_search.py`), Morning Radar & Stalled Ideas (`ctx/morning_radar.py`), Clipboard Packager, Cross-Model Council Comparator, Concept Lineage, Thought Seismograph, Bi-Temporal Memory Guard, Delta Oplog Sync, and Three-Way Canvas Reconciliation.
- Added `tests/test_command_center_contracts.py` (10/10 contract tests).

## [1.7.0] — 2026-12-07
### Hardening, Secret Redaction & Multi-Platform Parity
- Added secret redaction on ingest, knowledge graph schema updates, Windows installer/tray suite, and initial Gemini Live Sync userscript parity.
