# Plan 034: Bug Remediation, Ecosystem Complaint Resolution & Memory OS Roadmap

**Date:** 2026-12-07  
**Sources:** `chat_context_code_audit_improvement_plan.md` & `cross_platform_ai_memory_mcp_architecture_dossier.md`

---

## 1. Code Audit Bug Remediation (Phases 1 & 2)

### Phase 1: Data Integrity, Search, Export & Security
- **`ctx/ingest.py`**:
  - Replace `seen_texts` set deduplication in `merge_messages()` with sequence-aware suffix-prefix overlap, streaming prefix continuation replacement, and virtualized window anchor alignment (preserves repeated short confirmations like `"yes"`, `"try again"`, `"continue"` and updates streaming turns in place).
  - Update `ingest_antigravity()` and `ingest_file()` to merge non-destructively via `merge_messages()` instead of `DELETE FROM messages` + full re-embed.
  - Add `sanitize_scraped_turn(role, text)` at ingest time to strip `"You said ..."`, `"##### Gemini said"` / `"###### Gemini said"`, `"Show thinking"`, and trailing sidebar chrome.
  - Lower Canvas minimum length from `250` to `30` chars and ignore `# ` comments inside fenced code blocks in `resolve_canvas_title()`.
- **`ctx/export.py`**:
  - Fix `c['id'][:8]` collision in `export_all_to_directory()` and `export_chats_to_zip()` by using `c['id'][-8:]` plus `seen_paths` counter fallback.
- **`ctx/server.py`**:
  - Fix inverted BM25 scoring (`abs(bm) / (1.0 + abs(bm))`).
  - Quote FTS5 tokens (`" OR ".join(f'"{t}"' for t in clean_tokens)`) and retain 2-char alphanumeric tokens (`Q1`, `Q2`, `UI`, `DB`, `AI`, `3D`, `OS`, `JS`, `TS`).
  - Add `_content_disposition(filename)` with ASCII fallback + RFC 5987 `filename*=UTF-8''...` to prevent `UnicodeEncodeError` on Greek/em-dash titles.
  - Restrict `CORSMiddleware` `allow_origin_regex` to Chrome extensions, `gemini.google.com`, `claude.ai`, `chatgpt.com`, and `localhost`/`127.0.0.1` (`allow_credentials=False`).
  - Guard `related()` against deleted `None` rows and batch-fetch chunks in a single `IN (...)` query.
  - Fix `api_pack()` (`get_context_pack`) budget starvation by splitting `max_chars` fairly across `chat_ids`.
  - Build `_get_chunk_index` arrays outside `_chunks_lock` before atomic swap.

### Phase 2: Database, Bi-Temporal Memory, Embeddings, Timeline & Sync
- **`ctx/db.py`**:
  - Add SQLite pragmas (`busy_timeout = 30000`, `synchronous = NORMAL`, `temp_store = MEMORY`).
  - Declare `memory_notes` in `SCHEMA` with bi-temporal/lifecycle columns (`category`, `status`, `superseded_by`, `expires_at`) and auto-migrate existing DBs.
  - Use `tokenize="unicode61 tokenchars '/._-:'"` on `chunks_fts` for code paths, versions, and `Q1.q2.c3` coordinates.
- **`ctx/mcp_server.py`**:
  - Add `update_memory_note` and `supersede_memory_note` tools; filter `list_memory_notes` by `status='active'` by default.
  - Add `get_digest` tool for fast extractive multi-resolution summaries of any chat or topic without LLM overhead.
- **`ctx/embed.py`**:
  - Prepend `[Chat: {title}]` to every chunk (`0..N`) and add 150-char sliding overlap on long paragraph splits.
- **`ctx/timeline.py`**:
  - Deduplicate canvases against `canvases` table by `(chat_id, date)`, tighten word-boundary regexes (`\bvft\b`, `\birm\b`), write cache via atomic `os.replace()`, and pre-warm at startup.
- **`ctx/cloud_sync.py`**:
  - Share `_strip_frontmatter()`, guard `_failed_paths` / `_rate_limit_until` under `self._lock`, verify `pandoc` `returncode == 0`, remove dead `prepare_gdocs_staging()`.
- **`ctx/importers.py`**:
  - Fix `parse_claude_text()` alternating user turn splitting.

---

## 2. Resolving Ecosystem Complaints & Exceeding Competitors
1. **Solve "Lazy Tool-Call / Turn-1 Blindness"** (*vs. Claude-Mem / Supermemory*):
   - Add a 1-click **"Copy Chat URL / Preload Tag"** button in the Chrome Extension widget (`content.js`) + `get_chat_by_url` O(1) lookup so web AIs can self-preload their exact thread on Turn 1 without search.
2. **Solve "No Forgetting / Context Bloat"** (*vs. Basic Memory / MemPalace #514*):
   - Bi-temporal `memory_notes` (`active` / `superseded` / `archived`, `superseded_by`, `expires_at`) + `supersede_memory_note` without Graphiti's Neo4j/Docker overhead.
3. **Solve "Flat Chunks vs. Multi-Resolution Summaries"** (*vs. Letta / MemGPT / RAPTOR*):
   - Zero-cost extractive `get_digest` MCP tool returning opening intent, canvases/artifacts, and latest state for any chat or topic cluster.
4. **Solve "Artifact & Canvas Drop-off"** (*vs. MemoryPlugin*):
   - Lowered 30-char Canvas threshold, code-block-safe title extraction, collision-safe exports, and `orphaned_canvases` parity checks.

### Future Phase 3–4 Backlog (Post-Release)
- Idle background ("sleep-time") extractive distillation of resolved bugs and preferences into `memory_notes`.
- Bidirectional `_VFT MD` / `canvases/` file watcher syncing disk edits back into `chats.sqlite` by content hash.
- Multimodal OCR/caption indexing for pasted screenshots and attachments.
