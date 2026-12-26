# Virtual Tab Manager (`ui/tabs.html`) — Design Document

> Companion to ADR #11 in [DESIGN_DECISIONS.md](DESIGN_DECISIONS.md#L167-L184).  
> Covers the architecture, card states, button rules, sleep (`💤`) / active-tab bug analysis, backend & extension contracts, and hard invariants for the Virtual Tab Landscape.

---

## 1. Overview & Architecture

The Virtual Tab Manager gives you a spatial infinite canvas for viewing, grouping, sleeping, slaying, and restoring browser windows and tabs without losing track of closed research tabs or burning RAM.

| Component | Path | Responsibility |
| --- | --- | --- |
| Canvas UI | `ui/tabs.html` | Renders window cards, tab cards, sub-aspect groups, duplicate badges, and action buttons. Polls `/api/open-tabs` and sends tab commands. |
| Backend API | `ctx/server.py` | Stores live tab reports, persistent ghost rosters, saved window snapshots, and queues commands/handovers for the browser extension. |
| Browser Extension | `extension/chrome_extension/background.js` | Watches Brave/Chrome tab & window events, pushes live snapshots to `/api/open-tabs`, and executes queued commands (`close`, `discard`, `open`, `move`, undo). |
| Persistent Ghosts | `data/ghost_windows.json` | Atomic JSON store of persistent `active-ghost` / `GHOST · CLOSED` window rosters and sub-aspects. |
| Saved Snapshots | `data/saved_windows.json` | Compacted window snapshots that can be restored or converted into persistent ghosts. |
| Browser Storage | `localStorage` | Holds `tm_slain_in_window_v1` (single tabs slain inside regular `LIVE` windows), canvas layout coordinates, custom rules (`vtl_custom_rules_v1`), prefs (`vtl_prefs_v1`, incl. configurable `maxHistory`), and UI history log (`vtl_action_history_v1`, default `50`, selectable `25/50/100/200/500`). Extension undo stack in `background.js` (`TAB_UNDO_MAX`) is set to `50`. |

---

## 2. Window Card Kinds & Lifecycle

| Card Kind | Internal `kind` / flags | Description |
| --- | --- | --- |
| `LIVE` window | `kind: 'window'` | A real open browser window. Slaying a single tab inside it **keeps the window `LIVE`** and ghosts only that one tab in place (stored in `tm_slain_in_window_v1`). |
| `ACTIVE GHOST` | `kind: 'active-ghost'`, `winOpen: true` | A persistent roster stored in `data/ghost_windows.json` and currently bound to an open browser window (`boundWindowId`). |
| `GHOST · CLOSED` / `DRAFT` | `kind: 'active-ghost'`, `winOpen: false` (or `kind: 'ghost'`) | `DRAFT` cards (`mode: 'preview'`) are **suggestions only**: deleting a `DRAFT` or clicking `×` on a row inside a `DRAFT` never closes real Chrome tabs. `pruneCoveredDrafts()` automatically strips/deletes draft entries whose tabs are already owned by an `ACTIVE GHOST` after **`Group & Open Window`** and **`Auto-Group Ghosts`**. Clicking `Open Window` converts it **in place** to `ACTIVE GHOST`, keeping its exact canvas position and dimensions. |
| `SAVED` snapshot | Stored in `data/saved_windows.json` | A compacted snapshot of a closed window. Can be restored or converted to a persistent ghost via `POST /api/open-tabs/windows/{snapshot_id}/to-ghost`. |

---

## 3. Tab Card States, Visual Anatomy & Badges

| State | Condition | CSS Class / Visual | Badge |
| --- | --- | --- | --- |
| **Awake live tab** | `tab_id != null && !_sleep && !active` | Full opacity white card | *(none for sleep/active)* |
| **Active tab in window** | `tab_id != null && active === true` | Currently focused tab in its browser window. `border-left: 3px solid var(--accent)` (`.tab-card.active-tab, .node.active-ghost .tab-card.active-tab`, `ui/tabs.html:141`) | `ACTIVE` (`.active-tag`) |
| **Sleeping / Discarded** | `tab.discarded \|\| tab.status === 'unloaded'` (`_sleep === true`) | `.tab-card.sleeping` (`opacity: 0.72; background: #f8fafc`) | `SLEEPING` (`.sleep-tag`) |
| **Closed ghost tab** | `_ghostState === 'closed'`, `tab_id == null` | `.tab-card.ghost-closed` (dotted border, `opacity: 0.52`; opacity `1` inside offline ghost cards) | `CLOSED` (`.status-closed`) |
| **Elsewhere tab** | `_ghostState === 'elsewhere'` | `.tab-card.ghost-elsewhere` (blue `3.5px` left border, `#eff6ff` fill) | `IN: <win>` (`.status-elsewhere`) |
| **Extra tab** | `_ghostState === 'extra'` | `.tab-card.ghost-extra` (dashed teal border, `#f0fdfa` fill) | `+ IN WIN` (`.status-extra`) |

**Additional badges rendered alongside state badges:**
- `WEB` (`.web-tag`) — shown when `!isAiTab(tab)`.
- `DUP #i (×N)` (`.dup-tag`) — duplicate key match; clicking jumps to the next duplicate copy.
- Live Chrome tab group badge (`.live-grp-tag`) — shown on `LIVE` window cards when `tab.group_title` is set.
- Auto-tags from `tab.tags` (e.g., `gemini`, `orbcat`, `vft`, `docs.google.com`), enriched from `chats.sqlite` topics/tags and expanded keyword rules.
- **Floating Tag Picker (`#tag-picker-popover` via `+ tag` button):** Modeled after `artifact-recall-management`'s `buildFloatingTagPicker` — click-to-toggle chips, frequency-sorted pool of previously added user tags + existing canvas tags + presets, live autocomplete dropdown, and **`+ Create "<tag>"`** on Enter or click. Every tag pill on a tab card also has an **`×`** button to remove custom tags or hide auto-tags (`vtl_tab_hidden_tags_v1`), and every tag add/remove/toggle is pushed onto `uiUndoStack` (**`Undo`** / **`Ctrl+Z`**). Saved per tab in `vtl_tab_tags_v1`.

---

## 4. Action Button Matrix (Current vs. Spec)

### Closed-Tab Card (`gs === 'closed'`)
| Button | Behavior | Status in `ui/tabs.html` |
| --- | --- | --- |
| `↳` | Assign or move tab into a sub-aspect (ghost / active-ghost cards only) | Implemented (`ui/tabs.html:2280-2285`) |
| `Re-open` | Opens tab awake (`action: 'open', active: true`), targeting `boundWindowId` or `window_id` if open | Implemented (`ui/tabs.html:2287-2314`) |
| `💤` | Spawn tab **sleeping** (`action: 'open', active: false, discard: true`), targeting `boundWindowId` or `window_id` if open | Implemented (`ui/tabs.html`, ADR #11) |
| `×` | Remove closed tab from `tm_slain_in_window_v1` (live window) or `ghost_windows.json` roster (active ghost) | Implemented (`ui/tabs.html:2315-2344`) |

### Live / Elsewhere / Extra Tab Card (`tab_id != null`)
| Button | Condition | Behavior |
| --- | --- | --- |
| `↳` | `active-ghost` or persisted `ghost` | Assign/move tab into a sub-aspect |
| `Pull` | `gs === 'elsewhere'`, `active-ghost`, `winOpen && boundWindowId != null` | Move tab from its other window into this ghost's window & tab group |
| `Pin` | `gs === 'extra'`, `active-ghost` | Save tab into the persistent ghost roster |
| `Focus` | Always (`tab_id != null`) | Focus tab in Brave/Chrome via `POST /api/open-tabs/focus` |
| `💤` | `!tab._sleep` | Force-sleep (discard) live tab via `action: 'discard'` to free RAM; disabled with tooltip on `tab.active` tabs |
| `Handover` | `isAiTab(tab)` | Queue an insert-only draft note into the AI chat tab via `POST /api/open-tabs/handover` |
| `Slay` | `window` or (`active-ghost` && `gs !== 'extra'`) | Close live tab in browser and keep it in place as a dotted `CLOSED` ghost card |
| `×` | `window`, `ghost`, or `active-ghost` | Delete/close tab permanently (closes live tab and removes from ghost roster; undoable via Undo / History) |

### Window Header Buttons
- Header uses a wrapping flex layout (`.node-header` with `flex-wrap: wrap`) that prioritizes the window name: `.node-title-wrap` gets `flex: 1 1 180px` and allows up to **2 lines** (`-webkit-line-clamp: 2`), while `.node-actions` wraps cleanly onto a second right-aligned row when buttons would otherwise crush the title.
- `Focus` — bring window to front.
- `+ Sub-aspect` — add a sub-aspect group inside a ghost window.
- `Regroup ▾` — split button on ghost headers: clicking **`Regroup`** runs auto-match using the current Pull mode (`Soft`/`Hard`); clicking **`▾`** opens a menu with **`Soft regroup (LIVE only)`**, **`Hard regroup (all groups)`**, **`Custom regroup (soft)…`**, and **`Custom regroup (hard)…`** (keyword/domain prompt, matching strictly those custom terms).
- **`Resurrect (C)`** — re-opens **ONLY closed/slain tabs** sleeping inside this window (`action: 'open', active: false, discard: true`). Never pulls tabs from other open windows.
- **`Pull (E)`** — moves tabs that are currently open in other windows into this window (`action: 'move'`). Never re-opens closed tabs.
- **Clickable ghost-route links:** Clicking any solid ghost-route line opens a menu to either **`→ Pull into "<ghost>"`** or **`× Drop from "<ghost>" list (keep tab open)`**.
- `Slay` — close the window's live tabs while keeping the ghost card in place.
- `×` — remove/close the card.

### Tab Search (`#tabSearchWrap`)
- Live multi-term search input in the toolbar matching against each tab's `title`, `url`, `chat_id`, `summary`, `tags`, state (`open`/`elsewhere`/`closed`/`extra`, `sleeping`/`awake`, `active`), parent window title, and `sub_group` (`card.dataset.searchText`).
- Highlights matches (`.search-hit`), emphasizes the active match (`.search-current`), dims non-matching tabs (`.search-dim`) and zero-hit windows (`.search-node-dim`), and re-applies cleanly after `render()` without jolting the camera.
- **`Feelers` toggle (`#btnSearchFeelers`):** Draws curved SVG connector lines from the bottom center of the search box down to every highlighted tab card (thicker solid line for the current match, dashed for other matches, hollow dot when scrolled out of view).
- **Clickable duplicate links (`#dup-link-menu`):** Every dashed duplicate link line has a `14px` invisible hit-target (`pointer-events: stroke`). Hovering thickens it; clicking opens a menu right at the cursor to close either duplicate copy (showing window name and `ACTIVE`/`SLEEPING`/`AWAKE` state) via `closeSingleTab()` (undoable).
- Keyboard shortcuts: **`/`** or **`Ctrl+K`** (focus search), **`Enter`** / **`Shift+Enter`** (next/previous match, auto-panning & scrolling into view), **`Esc`** (clear and blur).

### Unoverlap (`#btnUnoverlap`) & Tidy Grid (`#btnArrangeGrid`)
- **`Unoverlap`:** Toolbar button next to `Reset View` that reads actual rendered card dimensions, resolves pairwise overlaps with a `24px` gap (pushing the later card along the smaller overlap axis to keep your rough layout), redraws link threads, and saves the new coordinates.
- **`Tidy Grid`:** Arranges all windows into **4 balanced quadrants** separated by a `90px` cross-gutter (tight `20px` packing inside each quadrant using actual card widths): **Top-Left:** Active Ghosts (open) · **Top-Right:** Live windows · **Bottom-Left:** Closed Ghosts · **Bottom-Right:** Drafts / Saved / Groups. Auto-fits the entire 2×2 landscape into view and saves layout.
- **`Undo` (`#btnUndo` / `Ctrl+Z`):** Unified LIFO undo stack (`uiUndoStack`, capped at `maxHistory`) covering **layout actions** (`Tidy Grid`, `Unoverlap`, window drags), **ghost roster actions** (`Regroup`, `Group Tabs`, `Merge`, `Open Window`, incl. restoring tabs stolen in Hard pull), and falling back to **Chrome extension undo** (`tabUndoStack`, `TAB_UNDO_MAX = 50`) for tab `close`/`move`/`group` operations.

### Group Tabs (`#btnGroupTabs`) & Group Rules (`#btnRules`)
- **`Group Tabs` (`#group-tabs-popover`):** Standalone one-off grouping pass — pick **`Site (domain)`**, **`Title + URL`**, or **`Title only`**, enter comma-separated keywords/domains, optional group name & color, choose **`Pull`** (**`Soft`**: unsorted `LIVE` windows only, default; **`Hard`**: also moves matching tabs out of other established groups), and click **`Group Now`**. Does not save a permanent rule.
- **`Group Rules` (`#rules-popover`):** Saved rules persisted in `localStorage` (`vtl_custom_rules_v1`), run first by **`Auto-Group Ghosts`** and **`Regroup`**. Clean list of saved rules with add/delete and **`Run Auto-Group`**. Both **`Regroup`** and **`Group Tabs`** respect `prefs.pullMode`.

---

## 5. Sleep (`💤`) & Active-Tab Semantics (Bug Analysis)

### Platform Limit (Chromium / Brave)
Chromium's `chrome.tabs.discard(tabId)` cannot discard the **active** tab of a window. In `extension/chrome_extension/background.js:2723-2734`, calling `action: 'discard'` on an active tab fails and reports:
> `'Could not sleep tab (active tab or unsupported URL)'`

### Why `Matthew's Teachings on End Times` Appeared Awake With No `💤` Button (Resolved)
Three things previously combined in `ui/tabs.html` to make an active tab look broken:

1. **Button silently hidden (`ui/tabs.html:2400`):** Previously checked `if (!tab._sleep && !tab.active)`, omitting `💤` with no explanation.
2. **Active-tab border overridden by CSS specificity (`ui/tabs.html:139` vs `:141`):** `.node.active-ghost .tab-card` (specificity `0,3,0`) set `border-color: rgba(15,23,42,0.08)`, overriding `.tab-card.active-tab` (specificity `0,2,0`) so the blue left stripe vanished inside `ACTIVE GHOST` cards.
3. **No `ACTIVE` badge (`ui/tabs.html:2261-2274`):** `tagsHtml` rendered `CLOSED`, `IN: ...`, `+ IN WIN`, `WEB`, `SLEEPING`, and `DUP`, but never rendered an `ACTIVE` tag.

### Implemented Fix (Option A)
1. **CSS specificity fixed:** `.tab-card.active-tab, .node.active-ghost .tab-card.active-tab` preserves the visible `border-left: 3px solid var(--accent)` stripe inside `ACTIVE GHOST` cards.
2. **`ACTIVE` badge added:** `activeBadge` renders `<span class="tag active-tag">ACTIVE</span>` when `tab.active && !tab._sleep && gs !== 'closed'`.
3. **Disabled `💤` button with tooltip:** For `!tab._sleep && tab.active`, `💤` stays visible as a disabled button (`.tab-btns button:disabled`) with tooltip `"Active tab — switch tabs in Brave to sleep"`.

---

## 6. Backend & Extension Contract

### REST Endpoints (`ctx/server.py`, lines 9196–10543)
- **Live tab state & commands**
  - `POST /api/open-tabs` (9196) — extension pushes live tabs/windows/groups snapshot
  - `GET /api/open-tabs` (9271) — UI fetches current snapshot
  - `GET /api/open-tabs/pending` (9298) — extension polls queued commands
  - `POST /api/open-tabs/focus` (9306) — focus a tab/window
  - `POST /api/open-tabs/command` (9340) — queue `close`, `discard`, `open`, or `move`
  - `POST /api/open-tabs/undo-result` (9614) / `GET /api/open-tabs/undo-status` (9634)
- **Saved snapshots (`data/saved_windows.json`)**
  - `GET /api/open-tabs/windows` (9448)
  - `POST /api/open-tabs/windows/save` (9456)
  - `POST /api/open-tabs/windows/restore` (9514)
  - `DELETE /api/open-tabs/windows/{snapshot_id}` (9543)
  - `POST /api/open-tabs/windows/{snapshot_id}/to-ghost` (10143)
- **Persistent ghosts (`data/ghost_windows.json`)**
  - `GET /api/open-tabs/ghosts` (9747)
  - `POST /api/open-tabs/ghosts/apply` (9755)
  - `POST /api/open-tabs/ghosts/save` (9848)
  - `POST /api/open-tabs/ghosts/save-batch` (9908)
  - `POST /api/open-tabs/ghosts/{ghost_id}/bound` (9975)
  - `POST /api/open-tabs/ghosts/archive-window` (10083)
  - `POST /api/open-tabs/ghosts/reset` (10193)
  - `DELETE /api/open-tabs/ghosts/{ghost_id}` (10214)
- **Sub-aspects (sub-groups)**
  - `POST /api/open-tabs/ghosts/{ghost_id}/subgroups` (10230)
  - `DELETE /api/open-tabs/ghosts/{ghost_id}/subgroups/{sub_id}` (10266)
  - `POST /api/open-tabs/ghosts/{ghost_id}/subgroups/{sub_id}/compact` (10297)
  - `POST /api/open-tabs/ghosts/{ghost_id}/subgroups/{sub_id}/reopen` (10365)
- **Tab interaction**
  - `POST /api/open-tabs/handover` (10414) — insert-only draft note into an AI tab
  - `POST /api/open-tabs/read` (10459) / `POST /api/open-tabs/read-result` (10543)

### Extension Listeners & Command Executor (`extension/chrome_extension/background.js`)
- **Event listeners (lines 262–297):**
  - `chrome.tabs.onActivated`, `onUpdated`, `onRemoved`, `onCreated`, `onMoved`, `onAttached`, `onDetached`
  - `chrome.tabGroups.onCreated`, `onUpdated`, `onRemoved`
  - `chrome.windows.onCreated`, `onRemoved`
  - Most structural events call `scheduleOpenTabsReport(300)` to sync changes quickly.
- **Command handlers (lines 2713–2765):**
  - `close`: captures undo snapshot, removes tab(s), reports immediately.
  - `discard`: runs `_safeDiscardTab(id)` on each tab ID, reports result (`Put N tab(s) to sleep` vs `Could not sleep tab (active tab or unsupported URL)`), refreshes report.
  - `open`: if `cmd.discard && cmd.active === false`, calls `_createLazyTab(...)`; otherwise calls `chrome.tabs.create(...)` (falling back to no `windowId` if target window is gone).
  - `move`: captures undo snapshot, runs `_moveTabsSafe(...)` with optional group assignment/color/collapse.

---

## 7. Hard Invariants & Anti-Goals (`Tab Groups+` Model)

Consolidated from `docs/DESIGN_DECISIONS.md` (ADR #11), the `Tab Organizer Fix` chat (`gemini-f759b833f0b0262c`), and the `Tab Groups+` direction:

0. **Closing a tab in Chrome/Brave acts as `Slay`, not permanent delete:** Because persistent rosters live in `data/ghost_windows.json`, closing a tab inside Chrome/Brave drops its `tab_id` and automatically flips it to a dotted `CLOSED` card in the group. Only explicitly clicking **`×`** removes it from the group permanently.
0b. **Dual group mode toggle (`Chrome Grp` ↔ `Window Grp`, `vtl_ghost_group_mode_v1`):**
   - **`Window Grp`** (default virtual group): the whole Chrome window acts as the group; any new tabs opened in that window appear inside the same card.
   - **`Chrome Grp`** (explicit Chrome tab group): wraps the group's saved live tabs into a real Chrome tab group (`action: 'group'`), visually dividing the window between the group's roster tabs and any other (`+ IN WIN` / unpinned) tabs in that window. Switching back ungroups in Chrome (`action: 'ungroup'`).
1. **Keep `×` and `Slay` distinct:**
   - `×` permanently deletes/closes (removes from browser and ghost roster).
   - `Slay` closes the live tab in the browser while keeping it **in place** as a dotted `CLOSED` ghost card.
2. **Do not promote a `LIVE` window to `ACTIVE GHOST` when slaying a single tab.** Only that tab becomes a dotted ghost row inside the same card.
3. **Never wipe the board on transient empty polls.** `loadAll()` must preserve existing live tabs if `/api/open-tabs` temporarily returns an empty list or errors out, so the UI never flashes `0 tabs · 0 windows`.
4. **Preserve per-card `.node-body` `scrollTop` across `render()`.** Implemented via `prevScrollTops` (`ui/tabs.html:2021-2024`, restored at `2563`).
5. **Respect real Chrome tab `index` order.** Tabs are sorted by numeric `index` (`ui/tabs.html:1704-1705`) and kept updated by `chrome.tabs.onMoved` / `onAttached` / `onDetached` / `onCreated` (`background.js:292-297`).
6. **Consistent terminology & in-place promotion:**
   - Ghost window header uses **`Resurrect (N)`** (`ui/tabs.html:2114`), never `Sync (N)`.
   - Individual `CLOSED` tab restore uses **`Re-open`** (`ui/tabs.html:2288`), never bare `Open`.
   - Clicking `Open Window` on a `GHOST · SAVED` card converts that exact node in place to `ACTIVE GHOST` (preserving `(x, y, width, height)`) instead of deleting the card and spawning a duplicate somewhere else (`applyGhostWindow`).

---

## 8. Open Implementation Gaps

- **Active-tab visibility & sleep UX (implemented — Option A):** `.node.active-ghost .tab-card.active-tab` border fix, `ACTIVE` badge, and disabled `💤` button with tooltip in `ui/tabs.html`. Also wrapped base `.node.ghost` / `.node.active-ghost` `.tab-card` rules in `:where(...)` so `:hover`, `.sleeping`, `.dup`, `.staged`, `.ghost-elsewhere`, and `.ghost-extra` styles work cleanly inside ghost cards. Pending visual check after `Ctrl + Shift + R`.
- **`💤` (spawn-sleeping) button on `CLOSED` cards (implemented):** Enabled for `active-ghost`, `window`, and persisted `ghost` cards (`action: 'open', active: false, discard: true`). Pending live check after `Ctrl + Shift + R`.
- **In-place `GHOST · SAVED` → `ACTIVE GHOST` promotion (implemented):** `applyGhostWindow` converts the card in place (preserving `(x, y, width, height)` via `saveLayout`) instead of removing and respawning it. Pending live check after `Ctrl + Shift + R`.
- **Live verification pending:** Confirm `scrollTop` preservation (`ui/tabs.html:2021-2024, 2563`), new-window detection (`background.js:292-297`), and tab `index` reordering (`ui/tabs.html:1704-1705`) in Brave after reloading the extension and hard-refreshing (`Ctrl + Shift + R`) Virtual Tab Landscape.
