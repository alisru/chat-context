# Chat Context Release Audit: Complete Multi-Pass Analysis (v1.6+)

**Audited Archive:** Updated `chat_context_release.zip` and `chat_context_mcp_pack.zip`  
**Audit Date:** December 7, 2026 (Pass 3 + Pass 4 Deep Audit + Live `eval_bench.py` Run)

---

## 1. Verified Resolved in Updated `chat_context_release.zip`
* `start_chat_context.bat` & `mcp_skill_pack/CONNECT.md`: Removed the leaked Bearer token and hardcoded personal ngrok domain; added `.venv` auto-creation and `data\ngrok_url.txt` support.
* `ctx/db.py` & `ctx/mcp_server.py`: Added `entity_key`, `valid_from`, and `valid_to` columns + `idx_memory_notes_entity` index on `memory_notes`.
* `ctx/ingest.py`: Added `redact_secrets()`, `merge_messages()` Case 3b fuzzy anchor alignment, and `BEGIN IMMEDIATE` in `ingest_payload()`.
* `ctx/server.py`: Upgraded `_search` hybrid mode to RRF (`k=60`) with a `0.22` cosine abstention floor.
* `extension/chrome_extension/`: `background.js` caches `activeBaseUrl` in `chrome.storage.session`; `content.js` adds `sendMsgAsync()` retries (`[100, 200, 400] ms`) and `window.navigation` SPA hooks.
* `tests/eval_bench.py`: Added an automated 4-test regression & latency suite.

---

## 2. Critical & High-Severity Bugs Uncovered Across All Modules

### A. Ingestion, Test Suite & Bi-Temporal Memory (`tests/eval_bench.py`, `ctx/ingest.py`, `ctx/mcp_server.py`, `ctx/db.py`)
1. **`tests/eval_bench.py:81` Clean-Machine Crash:** `test_mcp_latency()` queries `DB_PATH` directly without initializing a temp DB, failing with `sqlite3.OperationalError: no such table: chats` on fresh checkouts.
2. **`redact_secrets()` Bypasses (`ctx/ingest.py:40-43, 187, 246, 554, 691`):** Misses `github_pat_`, `AKIA`/`ASIA`, `Authorization: Bearer`, JWTs (`eyJ...`), `sk_live_`, `hf_`, `gsk_`, PEM keys, and unclosed/nested/attributed `<private>` tags; never called in `ingest_antigravity()`, `ingest_file()`, `title`, or `canvases`.
3. **`merge_messages()` Case 3b Fragility (`ctx/ingest.py:403-438`):** Fails when scrolled-up DOM windows end before the existing tail (`span > len(in_keys)`) or when one short mutated turn (`"ok"` vs `"okay"`) falls below `0.75` ratio, falling through to Case 4 duplication.
4. **Bi-Temporal `memory_notes` & `BEGIN IMMEDIATE` Gaps (`ctx/mcp_server.py`, `ctx/db.py`):** `list_memory_notes` lacks `at_time`, ignores `valid_from`/`valid_to`, and compares `+00:00` vs `Z` ISO strings (`'Z' > '+'`); `supersede_previous` defaults to `False` even with `entity_key`; `idx_memory_notes_entity` is non-unique; `supersede_memory_note` allows superseding non-active rows and drops `tags`; `mcp_server.py` write paths lack `BEGIN IMMEDIATE` + `rollback()`.

### B. Search, Embedding, Timeline & Insights (`ctx/server.py`, `ctx/embed.py`, `ctx/timeline.py`, `ctx/insights.py`)
5. **Hybrid Search Math & Pool Bugs (`ctx/server.py:627, 694-805`):** `0.22` floor is too low for `bge-small-en-v1.5` (unrelated pairs score `0.35-0.55`, and RRF `s_rank=1` inflates drift to `0.44`); FTS5 `LIMIT 1000` lacks `ORDER BY rank ASC`; 300-char `preview` hides matches in chars `301-1500`; un-embedded chunks (`emb IS NULL`) are invisible; `round(final_score, 3)` runs before sorting; no intra-chat turn-recency decay or `fastembed.TextCrossEncoder` Stage-2 reranker.
6. **`ctx/embed.py` Idle Unload Never Scheduled & Full FTS5 Rebuilds (`L36-45, L140, L168`):** `_schedule_unload()` is defined at `L27` but never called in `model()` or `embed_texts()`, keeping ONNX weights in RAM permanently; `embed_pending()` runs full-corpus `chunks_fts('rebuild')` every 50 chats.
7. **`ctx/timeline.py` Canvas Double-Counting, Non-Atomic Cache & Cold-Start Timeouts (`L19-24, 67-92, 116-130, 181-186, 248-254`):** Date mismatch (`cv.updated[:10]` vs `m.ts[:10]`) double-counts canvases while suppressing a second same-day canvas; `_CACHE_MEM` is unlocked and shared `.tmp` races across threads; cold start runs 12 unindexed `LIKE` scans synchronously on MCP requests; `\b343\b`/`\birm\b`/`\bnen\b`/`\bkanon\b` cause regex false positives.
8. **`ctx/insights.py` SQL Wildcard, Starvation & Dead-Code Bugs (`L91-114, 134-159`):** `trace_concept_evolution()` does not escape `%`/`_`/`\` in `LIKE ?`, and `LIMIT limit * 3` before `seen_chats` lets one noisy chat starve results; `find_unfinished_ideas()` omits 4 `_IDEA_RX` patterns from its SQL `LIKE` filter (dead code) and matches `%todo%` substrings.

### C. Extension, Userscript, Exports, UI & Skill Pack (`content.js`, `background.js`, `export.py`, `importers.py`, `ui/timeline.html`, `mcp_skill_pack/`)
9. **Broken `Topics` Tab in Extension Drawer (`background.js:189`):** Calls `/api/topics_tree`, which does not exist in `ctx/server.py` (404 error).
10. **`content.js` Runtime Crash, XSS & Race Bugs:**
    * **Undeclared `currentQuery` (`L783, 1059, 1102`):** Throws `ReferenceError` when clicking Insert Context Pack on `Related` or clicking a topic badge before searching.
    * **Reflected XSS & Incomplete `escapeHtml()` (`L729, 742, 1010, 1013, 1124`):** `showLoading()`/`showEmptyState()` inject raw `msg` into `innerHTML`; `item.type`/`item.topic_id` are unescaped; `escapeHtml()` misses `'`.
    * **`</context>` Breakout & Selector/SVG Crashes (`L439, 1702`):** `insertIntoGeminiPrompt()` allows `</context>` breakout; `extractChatGPTChat()` (`L1702`) crashes with `TypeError` on SVG `className` (`SVGAnimatedString`).
    * **Censor Race & Retry Bypass (`L1249, 1308, 2453, 2531-2561`):** `performSync` (`L2453`) bypasses `sendMsgAsync()`; `SYNC_CHAT` `.catch()` in `background.js` never retries `fetch()` on `newUrl` and lacks `AbortController`; `applyCensorCheck()` races on fast SPA navigation; `extractCanvases()` still drops `<250`-char canvases (`L1975`).
11. **`gemini_sync_userscript.js` Parity Gaps:** Hardcodes port `8765`, lacks `normalizeGeminiUrl()`, lacks `CENSOR_CHAT`/`CHECK_CENSORED`, lacks `iframe`/`artifact-card` extraction, and lacks SPA route-change handling.
12. **Stored `javascript:` XSS in HTML Exports & Timeline UI (`export.py:182`, `ui/timeline.html:176`) + `export_chats_to_zip` `cid[:8]` (`export.py:420`):** Unvalidated `url` schemes allow `javascript:` links; `export_chats_to_zip()` still uses `cid[:8]` instead of `cid[-8:]`.
13. **Stale `SKILL.md` Files & `importers.py` Fragility:** All 5 `SKILL.md` files in `mcp_skill_pack/` omit `get_digest`, `update_memory_note`, and `supersede_memory_note`; `importers.py:116` hardcodes personal Gem name `Alethekanon` and `L304` hardcodes `mdl-cell--6-col`; `server.py:521` `related_live()` lacks `canonicalize_chat_ref()` on `url`; `start_chat_context.bat` lacks Python 3.10-3.13 / `WindowsApps` stub / `vcruntime140_1.dll` guards.
