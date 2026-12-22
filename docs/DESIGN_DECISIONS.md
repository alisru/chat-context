# Chat Context — App-Layer Design Decisions & Known Traps (ADR Log)

Companion to [FEATURE_METHOD_CODE_MATRIX.md](FEATURE_METHOD_CODE_MATRIX.md) (which covers the Gen 1–6 search, chunking, and parable engines).

Each entry records **5 fields** so future agents keep what works, avoid repeating known bugs, and still have clear goals when inventing better alternatives:
1. **Goal** — invariant that must hold
2. **Known Traps / Anti-Goals** — what broke before (do not re-introduce)
3. **Current Mechanism** — exact file & symbol
4. **Alternatives Evaluated & Why Rejected**
5. **Measured Proof**

---

## 1. Isolated Exiting ONNX Embedding Worker
- **Goal:** Keep `ctx.server` idle RAM low (~80–110 MB WS) without losing local CPU embeddings (`BAAI/bge-small-en-v1.5`).
- **Known Traps / Anti-Goals:** Loading ONNX Runtime directly inside `ctx.server` leaks ~300–500 MB+ of arena memory that Python GC never returns to Windows.
- **Current Mechanism:** `ctx/embed_worker.py` + `ctx/embed.py` (`_embed_via_worker()`). Runs ONNX in a subprocess over stdin/stdout JSON-lines with `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, exiting automatically after 60s idle or `unload_model()`.
- **Alternatives Evaluated & Why Rejected:**
  - *In-process ONNX unload*: Python/CRT arenas stay fragmented in the server process.
  - *Cloud embedding API*: Violates local-first / zero-API-cost constraint.
- **Measured Proof:** Server idle working set dropped from `517.91 MB` WS (peak `1,212 MB`) to `78–110 MB` WS; cold spawn `1,380 ms`, warm `12.2 ms`.

---

## 2. Desktop Window Modes & RAM Trade-Offs
- **Goal:** Offer both a self-contained native window *and* a low-RAM standalone chromeless window switchable live from **System → Overview**.
- **Known Traps / Anti-Goals:**
  - Putting the mode dropdown in the Tkinter Control Panel header (keep it in **System → Overview**).
  - Running `shutdown_app()` when `relaunch_workspace` kills the old window (`proc.wait()` in the startup thread must check `if main_app_proc.get("proc") is proc:`).
  - Calling `root.after(0, _restore_console)` after launching `app_shared` / `browser` mode (pops the Console in front of the user).
  - Calling `shutdown_app()` from `on_close()` in `app_shared` mode where the launcher `Popen` exits immediately (`_is_main_workspace_window_open()` checks live `"Chat Context"` `Chrome_WidgetWin` windows before shutting down).
- **Current Mechanism:** `ctx/control_panel.py` (`get_ui_window_mode`, `set_ui_window_mode`, `open_app_popup`, `relaunch_workspace`), `ctx/server.py` (`GET/POST /api/ui/window-mode`), `ui/index.html` (`System → Overview`).
- **Alternatives Evaluated & Why Rejected:**
  - *Tkinter rendering HTML directly*: Impossible — Tkinter has no CSS/JS engine.
  - *Tauri / Neutralino / NiceGUI*: All still wrap system `WebView2` on Windows (same Chromium memory profile for a full SPA) while adding rewrite/build complexity.
  - *Flet*: Flutter canvas engine; cannot host arbitrary HTML/JS Canvas apps.
  - *Eel*: Largely unmaintained.
  - *Isolated Edge `--user-data-dir` as "low RAM"*: Spawns a full 8-process Edge tree (~442 MB WS), nearly identical to WebView2 (~467 MB WS).
- **Measured Proof (Windows idle WS):**
  - Server alone / Browser tab: `~80–110 MB` WS
  - Server + Control Panel + ngrok + **Shared Browser `--app=`**: **`~200–225 MB` WS**
  - Server + Control Panel + ngrok + **Isolated Edge `--app=`**: `~645 MB` WS
  - Server + Control Panel + ngrok + **Standalone WebView2**: `~750 MB` WS

---

## 3. Crisp Single Shared Windows 11 Taskbar Icon
- **Goal:** All Chat Context windows (Console, Main Workspace, Canvas Harness popups) share **1 sharp taskbar icon group** (`ChatContext.App`) at native Windows 11 DPI.
- **Known Traps / Anti-Goals:**
  1. `ui/icon.ico` missing `24×24` frame (Windows 11 taskbar draws at `24×24` at 96 DPI; missing it causes blurry `16→24` or `32→24` scaling).
  2. `<link rel="icon" href="/icon.svg">` or `128×128` `/icon.png` overriding `/favicon.ico` in Chromium `--app=` mode.
  3. Calling `WM_SETICON` once and breaking immediately — Chromium overwrites `WM_SETICON` ~1s later when the page favicon finishes loading.
  4. Substring matching `if "chat context" in wtitle:` — mistakenly modifies normal Brave/Chrome tabs like `"Chat Context Showcase - Google Gemini - Brave"`.
  5. Tkinter's `root.winfo_id()` returns the *inner frame* HWND, not the real top-level taskbar HWND (`int(root.wm_frame(), 16)` with `GetParent` fallback).
  6. Tkinter `withdraw()` → `deiconify()` resets the window's taskbar `AppUserModel.ID` on Windows — must re-call `_bind_tk_aumid()` after `deiconify()`.
- **Current Mechanism:**
  - `ui/icon.ico` contains all 9 Windows sizes: `16, 20, 24, 32, 40, 48, 64, 128, 256` px.
  - `ui/index.html` links only `<link rel="icon" href="/favicon.ico" sizes="any">`.
  - `ctx/control_panel.py` (`_set_window_aumid_and_icon_win32`, `_apply_window_icon_win32_async`) sets `RelaunchIconResource`, `RelaunchDisplayNameResource`, and `AppUserModel.ID="ChatContext.App"` via `shell32.SHGetPropertyStoreForWindow` (pure `ctypes` COM vtable), then re-sends `WM_SETICON` (`24×24` / `256×256`) across `(0.4, 0.8, 1.5, 2.5, 4.0)` s.
  - `_bind_tk_aumid()` runs at startup and 80ms after `deiconify()` in both `show_console` and `_restore_console()`.
- **Measured Proof:** Verified live `ok=True` on `TkTopLevel` Console, `Chrome_WidgetWin_1` Main Workspace, and Canvas Harness popups.

---

## 4. Canvas Auto-Popup & Single-Window Focus
- **Goal:** When an AI edits a canvas, focus the existing Canvas Harness window cleanly (or open it if closed) and bring it to the front — never duplicate it and never steal focus from normal browser tabs.
- **Known Traps / Anti-Goals:**
  - Gating focus on `if cid in open_viewers:` (stale heartbeat set caused duplicate windows right after `ctx.server` had already focused the existing window).
  - Matching `title_hint` in `_score_canvas_window_title()` without requiring `"chat context harness"` or `pid_match` (matched `'Join the Gift Train - Brave'`).
  - Relying on Chromium's `--app=` spawn alone in Shared Browser mode (Windows 11 foreground lock opens it behind the active window unless explicitly focused after spawn).
- **Current Mechanism:**
  - `ctx/app_harness.py` (`_score_canvas_window_title`, `focus_canvas_window_win32`): returns `0` unless `"chat context harness"` in title or `pid_match`.
  - `ctx/control_panel.py`: always tries `focus_canvas_window_win32()` first before calling `open_app_popup()`, and spawns a brief `_bring_new_popup_front()` thread after opening.
- **Measured Proof:** `tests/test_app_harness.py` `7/7 OK`.

---

## 5. Canvas Harness: Full Markdown, Tables, LaTeX, Undo/Redo, Scroll-to-Edit & Diff
- **Goal:** Render AI-authored Markdown, GFM tables, and LaTeX accurately; auto-scroll and flash the changed line on live reload; provide Undo/Redo, unified diffs, `.patch` export, and 3-way merge tools for both humans and AIs.
- **Known Traps / Anti-Goals:**
  - Python f-string single braces inside embedded JS regex: `/^:?-{2,}:?$/` evaluates to `/^:?-(2,):?$/`, silently breaking **all** table rendering. Always double-escape: `-{{2,}}`.
  - Rejecting tables with blank lines between header, separator, and body rows (common in LLM-generated Markdown).
  - Letting Markdown formatting (`*`, `_`, `\`) run before stashing LaTeX math blocks or inline code spans.
- **Current Mechanism:**
  - `ctx/app_harness.py`: `renderMarkdown()` stashes inline code + math (`$$...$$`, `\[...\]`, `$...$`, `\(...\)`) before escaping/formatting, renders via KaTeX (`katex@0.16.11` with graceful code fallback), attaches `data-line` to every block, runs `_firstChangedLine()` + `.flash-highlight` on live reload, provides `↶`/`↷` Undo/Redo (`Ctrl+Z` / `Ctrl+Y`) over `canvas_versions`, and a `Diff` modal with `.patch` copy/download.
  - `ctx/diff_merge.py`: zero-dependency `compute_unified_diff()` and `three_way_merge(base, ours, theirs)` (auto-merges non-overlapping hunks; emits conflict markers + structured `{conflict_id, base, ours, theirs}` objects for overlaps).
  - `ctx/server.py`: `GET /api/app/{id}/diff`, `POST /api/app/{id}/merge`.
  - `ctx/mcp_server.py`: `canvases(mode="diff")` and `canvases(mode="merge_preview")`.
- **Measured Proof:** Live HTML `HAS_KATEX=True`, `HAS_UNDO=True`, `HAS_REDO=True`, `HAS_FLASH=True`, `HAS_DIFF_BTN=True`, `HAS_TABLE=true`, `NODE_CHECK rc=0`; unit test passed clean + overlapping 3-way merges.

---

## 6. SQLite Concurrency, Write Lock Queue & Self-Deadlock Prevention
- **Goal:** Prevent `OperationalError: database is locked` during concurrent ingest, watchers, and MCP tool calls without introducing a complex external DB or fragile disk queue.
- **Known Traps / Anti-Goals:**
  - Holding an open implicit write transaction on a FastAPI request connection (`ensure_*_schema(con)`) and then calling `_call_tool()` which opens a *second* connection and executes `BEGIN IMMEDIATE` → guaranteed self-deadlock (`database is locked`).
  - Importing non-existent `_run_tool` instead of `_call_tool(name, args)` from `ctx.mcp_server`.
- **Current Mechanism:**
  - `ctx/db.py`: `CHATS_WRITE_LOCK` (`threading.RLock`) + `run_with_sqlite_retry(fn, con=..., delays=(0.3, 0.8, 1.5, 3.0))`.
  - `ctx/ingest.py`: wraps `ingest_antigravity()` writes in `run_with_sqlite_retry()`.
  - `ctx/server.py`: always calls `con.commit()` before invoking `_call_tool("save_memory_note", ...)` inside approve endpoints.
- **Alternatives Evaluated & Why Rejected:**
  - *External disk write queue*: Adds replay/ordering failure modes when source transcripts are already re-read cleanly on each watcher tick.
- **Measured Proof:** Retry smoke test passed (`OK retried 3 times`); live `approve` / `approve-all` unlocked and committed cleanly.

---

## 7. Human-in-the-Loop Reviews & Superseded Recall Penalty (memhub-inspired)
- **Goal:** Let users treat AI memory writes as untrusted until reviewed, separate approval toggles by scope, and keep retired/superseded notes from outranking current decisions.
- **Known Traps / Anti-Goals:**
  - Burying review controls inside **System → Overview** where users can't find pending items or staged file edits.
  - Using a single global toggle when users want different trust levels for `memory`, `board`, `file`, and `canvas`.
- **Current Mechanism:**
  - `ctx/db.py`: `WRITE_MODE_SCOPES` (`memory`, `board`, `file`, `canvas`), `get_write_mode()` / `set_write_mode()`, `pending_memory_writes` table.
  - `ctx/mcp_server.py`: `save_memory_note` stages `board` vs `memory` writes when set to `"review"`; `list_memory_notes` applies **`- 0.4 * is_superseded`** to normalized FTS5 `bm25()` recall score.
  - `ctx/server.py`: `GET/POST /api/reviews/modes`, `GET /api/memory/pending` (with unified diffs vs. existing active notes), `POST /api/memory/pending/{id}/approve|reject`, `approve-all` / `reject-all`, and `GET /api/staged-edits` + `apply`/`drop`.
  - `ui/index.html`: dedicated **`🛡️ Reviews`** left-rail tab with live count badge, 4 scope toggles, color-coded diff cards, and Approve/Reject/Apply/Drop actions.
- **Measured Proof:** Live endpoints verified (`modes` returns all 4 scopes; `GET /api/memory/pending` serves real unified diffs).

---

## 8. Chrome Extension: `⬆ Backfill Page` & ID-Only Sidebar Skip
- **Goal:** Capture complete history from huge, lagging scheduled/task-mode chats without sidebar Backfill falsely skipping them.
- **Known Traps / Anti-Goals:**
  - `scrollChatToBeginning()` stopping after `20` steps / `2` stable checks (~1.3s of lag).
  - `isAlreadySynced()` skipping by normalized title (causes different chats with similar/generic titles to be skipped).
- **Current Mechanism:** `extension/chrome_extension/content.js`:
  - `toggleBackfillPage()` (`⬆ Backfill Page`): up to `300` scroll steps, detects active loading spinners (`[role="progressbar"]`, `mat-spinner`, `[aria-busy="true"]`), backs off `1.8s → 5.0s`, requires `6` consecutive stable checks, and runs `performSync(false, true)` incrementally as older turns appear.
  - `isAlreadySynced()`: skips strictly by `chatId` / `convoId`.
- **Measured Proof:** `node --check extension/chrome_extension/content.js` passed (`SYNTAX OK`).

---

## 9. Media Storage: AI-Only Capture & Format Reality
- **Goal:** Store only AI-generated images (never user uploads) without wasting disk space.
- **Known Traps / Anti-Goals:**
  - Leaving `#sys-img-user` / `#opt-user-img` checkboxes in UIs after backend disabled user uploads.
  - Assuming `WEBP` files are bloated — measured `1344×756` / `864×1152` Gemini WebP renders (`131–216 KB`) are **7.1–7.6× smaller** than PNG (`937–1,544 KB`) and smaller than JPG q85 (`141–232 KB`).
  - Note: Gemini occasionally serves identical pixel images with different container metadata (same exact byte size, different SHA-256), causing byte-hash dedup to store both.
- **Current Mechanism:** `extension/chrome_extension/content.js` (strictly `role === 'assistant'`), `ctx/media_store.py` (hard-blocks non-assistant roles; UI checkbox removed), `ui/index.html` (`#sys-img-user` removed).
