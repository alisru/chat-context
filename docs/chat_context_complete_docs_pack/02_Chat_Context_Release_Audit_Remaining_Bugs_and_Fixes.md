# Chat Context Release Audit: Remaining Bugs & Security/Stability Fixes

**Audited Archive:** `chat_context_release.zip` and `chat_context_mcp_pack.zip` (8,690 lines across `ctx/*.py`, `extension/chrome_extension/*`, `start_chat_context.bat`, `setup_sync.py`, `requirements.txt`, `mcp_skill_pack/`)  
**Audit Date:** December 7, 2026

---

## 1. Already-Resolved Items Verified in `chat_context_release.zip`
Direct inspection of the uploaded release zip confirms the following Pass-1 fixes are already implemented:
* `ctx/db.py`: `chunks_fts` upgraded to `tokenize="unicode61 tokenchars '/._-:'"`, `memory_notes` table declared with `category`, `status`, `superseded_by`, and `expires_at`, and `connect()` configures `PRAGMA busy_timeout = 30000`, `PRAGMA synchronous = NORMAL`, and `PRAGMA temp_store = MEMORY`.
* `ctx/server.py`: Wildcard CORS replaced with `allow_origin_regex`, `_content_disposition()` implements RFC 5987 UTF-8 export filenames, `bm25()` scoring corrected to `abs(bm) / (1.0 + abs(bm))`, and FTS5 tokens are double-quoted (`f'"{t}"'`).
* `ctx/mcp_server.py`: Expanded to 19 tools (`update_memory_note`, `supersede_memory_note`, `get_digest`, etc.) with zero bare `print()` calls polluting `stdout`.

---

## 2. Critical & High-Severity Bugs Uncovered in `chat_context_release.zip`

### [CRIT-1] Secret Bearer Token & Personal Ngrok Domain Leaked in Release Archive
* **Locations:** `mcp_skill_pack/CONNECT.md:10, 15, 39`, `start_chat_context.bat:5`, `README.md:28-31`, `docs/*.md`
* **Finding:** `mcp_skill_pack/CONNECT.md` inside the public release zip contains a live auth token (`token=JJfRuRvUuQWGndPV9mUGRIOSNIWUS0NF`), a personal static ngrok domain (`https://tameness-lanky-tinderbox.ngrok-free.dev`), and hardcoded developer paths (`E:\\Vector Field Theory\\VFT Docs\\chat_context\\.venv\\Scripts\\python.exe`). `start_chat_context.bat` also hardcodes `--url https://tameness-lanky-tinderbox.ngrok-free.dev`, which fails with `ERR_NGROK_334` for every other user. `README.md` and `docs/*.md` contain broken `file:///e:/Vector%20Field%20Theory/...` links.
* **Fix:** Rotate the exposed token immediately, replace hardcoded values in `CONNECT.md` with `<YOUR_TUNNEL_URL>` / `<YOUR_TOKEN>`, remove the hardcoded `--url` from `start_chat_context.bat`, and convert `file:///e:/...` doc links to relative Markdown paths.

### [HIGH-1] Clean-Machine Startup Failure (`start_chat_context.bat:7`)
* **Finding:** `start_chat_context.bat` executes `.venv\Scripts\python -m ctx.server`, assuming `.venv` already exists. The release zip ships no installer, `pyproject.toml`, or `uv` bootstrapper, so double-clicking `start_chat_context.bat` on a fresh Windows PC fails immediately.
* **Fix:** Replace `.bat` startup with a per-user Inno Setup installer bundling `uv.exe` + pinned Python 3.12 (`uv.lock`) and a `pystray` system tray launcher.

### [HIGH-2] `merge_messages()` Case 4 Can Duplicate an Entire 20-Turn Window (`ctx/ingest.py:387-390`)
* **Finding:** While `merge_messages()` handles exact suffix-prefix overlap (Case 1), trailing streaming continuation (Case 2), and shifted virtualized windows (Case 3), **Case 4 falls through whenever any single turn inside the visible DOM window mutates slightly** (e.g., KaTeX math rendering, `"Copy code"` button text, or `"Show thinking"` toggles). When Cases 1–3 fail, Case 4 executes `for r, ts, txt in inc: merged.append((r, ts, txt))`, duplicating all 20+ visible turns in SQLite.
* **Fix:** Before falling through to Case 4, run an anchor/fuzzy alignment scan matching any 2+ consecutive `(role, norm[:120])` turns (or high-similarity `SequenceMatcher` match against the last 30 `existing_msgs`), updating modified turns in place instead of appending the entire window.

### [HIGH-3] SQLite `SQLITE_BUSY` Upgrade Deadlock & 30s MV3 `fetch()` Cap (`ctx/server.py`)
* **Finding:** Write endpoints in `ctx/server.py` do not open transactions with `BEGIN IMMEDIATE`. In SQLite WAL mode, a deferred `BEGIN` that reads and then writes fails immediately with `SQLITE_BUSY` without honoring `busy_timeout` ([Bert Hubert](https://berthub.eu/articles/posts/a-brief-post-on-sqlite3-database-locked-despite-timeout/)). Additionally, `/api/ingest/chat` performs synchronous embedding work on the HTTP request path, risking Chrome MV3's hard 30-second `fetch()` termination cap ([Chrome SW Lifecycle](https://developer.chrome.com/docs/extensions/develop/concepts/service-workers/lifecycle)).
* **Fix:** Start every SQLite write transaction with `BEGIN IMMEDIATE` (or route writes through a dedicated writer queue), and make `/api/ingest/chat` commit raw turns and return `200 OK` immediately while queuing ONNX embedding asynchronously.

---

## 3. Medium-Severity Extension, Retrieval & Schema Bugs

### [MED-1] MV3 Service Worker Loses `activeBaseUrl` on 30s Sleep (`extension/chrome_extension/background.js:5`)
* **Finding:** `let activeBaseUrl = 'http://127.0.0.1:8767'` lives in module-level memory (`chrome.storage.session` is unused). Chrome kills MV3 service workers after 30s of inactivity, wiping `activeBaseUrl`; `content.js` also lacks exponential-backoff retries on `chrome.runtime.sendMessage()` for cold wakes (1–2% drop rate).
* **Fix:** Persist `activeBaseUrl` in `chrome.storage.session`, wrap `sendMessage` in 3-attempt exponential backoff (`100ms`, `200ms`, `400ms`), and use `chrome.alarms` instead of `setTimeout`.

### [MED-2] Blind to Claude Cross-Origin Artifacts & Gemini Closed Shadow DOM (`extension/chrome_extension/content.js`)
* **Finding:** `content.js` does not use `chrome.dom.openOrClosedShadowRoot()`, missing closed Shadow DOMs in Gemini Canvas/Enterprise, and cannot read Claude Artifacts inside cross-origin `claudeusercontent.com` sandboxed iframes.
* **Fix:** Traverse closed shadow roots with `chrome.dom.openOrClosedShadowRoot(el)` and add `"all_frames": true` / authenticated artifact JSON fallback for `claude.ai`.

### [MED-3] SPA Route Changes Rely on 1s Polling (`extension/chrome_extension/content.js`)
* **Finding:** Polling `location.href` every 1,000 ms creates a stale-DOM race window after `history.pushState` where old thread turns can be scraped under a newly switched `chatId`.
* **Fix:** Add `"webNavigation"` to `manifest.json`, listen to `chrome.webNavigation.onHistoryStateUpdated` in `background.js` (plus `window.navigation.addEventListener("navigate", ...)` in `content.js`), and flush/reset state immediately on route change.

### [MED-4] Uncalibrated Hybrid Score Fusion & Missing Abstention Floor (`ctx/server.py:785-792`)
* **Finding:** Weighted fusion (`0.65 * sim + 0.20 * bm_score + 0.15 * token_ratio`) mixes cosine similarity with rescaled BM25 scores, and `min_score` defaults to `0`, forcing noisy top-k hits on topic switches.
* **Fix:** Switch default hybrid fusion to Reciprocal Rank Fusion (`RRF, k=60`), add an optional local cross-encoder reranker (`FlashRank` / `jina-reranker-v1-tiny-en`), and enforce a calibrated cosine/cross-encoder abstention floor.

### [MED-5] `memory_notes` Lacks `entity_key` & Real-World Validity Bounds (`ctx/db.py:53-64`)
* **Finding:** `memory_notes` has `status` and `superseded_by`, but lacks `entity_key` (canonical grouping key for automatic contradiction invalidation) and `valid_from` / `valid_to` (separating real-world validity from system `created`/`updated` time).
* **Fix:** Add `entity_key TEXT`, `valid_from TEXT`, and `valid_to TEXT` with an index on `(entity_key, status, valid_from DESC)`.

### [MED-6] No Secret/PII Redaction Before FTS5/MCP Indexing
* **Finding:** Pasted API keys (`sk-...`, `AIza...`, `ghp_...`, `token=...`) and private snippets are stored verbatim in `chunks_fts` and exposed to MCP clients.
* **Fix:** Add ingest-time secret masking and `<private>...</private>` block stripping before chunking/embedding.
