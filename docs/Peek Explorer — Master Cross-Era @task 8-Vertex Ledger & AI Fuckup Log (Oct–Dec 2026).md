# **Peek Explorer — Master Cross-Era @task 8-Vertex Ledger & AI Fuckup Log (Oct–Dec 2026\)**

* **Updated:** 2026-12-13 (Synced through v1.0.111)  
* **Scope:** 44 canonical Peek Explorer chats across 6 Eras (10,156+ messages, 3,270+ raw user prompts through v1.0.96) PLUS full post-v1.0.96 audit of "Peek Explorer Bug Resolution" (gemini-d812c947a0308cba) and "Peek Explorer Icon Resolution" (gemini-a143aa42de2d420f, 219 messages, v1.0.97–v1.0.111).  
* **On-disk @task DB (v1.0.111):** project\_desires.json \+ semantic\_project.db (25 desires/anti-desires: D01–D15 \+ A01–A10; 13 tasks: T01–T13).

# **1\. Cross-Era Chat Inventory (Oct–Dec 2026\)**

| Era | Date Range | Chats | Sources | Total Messages | Raw User Prompts | Key Milestones |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| Era 1 | 2026-10-22 to 2026-11-12 | 8 (+2 pre-extracted) | Antigravity, Gemini, ChatGPT | 1,871+ | 717+ | Initial Windows file viewer concept, Landscape mode birth, Semantic Gluon DNA theory, gendered agent cookoffs, first competitor reviews |
| Era 2 | 2026-11-13 to 2026-11-22 | 14 | Antigravity, Gemini | 1,708 | 615 | Canvas2D vs. WebGL2 parity wars, 1-to-1 SVG icon overhaul (--ui-sw: 1.0px), tokenized SVG recoloring, OOP slicing, Windows 11 Fluent parity |
| Era 3 | 2026-11-23 to 2026-11-29 | 11 | Antigravity, Gemini | 1,307 | 478 | Deep competitor & Git dossiers, Git-function rooms, flush pop-out preview pane, first HTML testing harness, keybinding alternatives, drag handles |
| Era 4 | 2026-12-02 to 2026-12-06 | 4 | Gemini | 1,653 | 228 | 10-agent iterative refinement schedules, Clamped Interior Scale vs. Readable Floor conflict, end-to-end Git testing, zero-silent-catch & PM skill birth |
| Era 5 | 2026-12-07 to 2026-12-09 | 2 | Gemini, Antigravity | 633 | 169 (68 unique) | 10-agent disjoint hybrid find-fixer benchmark, Native inline rename law, virtual-grid sub-room carving, Files parity (Win+E, Ctrl+V, Miller), Temp-folder ZIP leak audit |
| Era 6 | 2026-12-11 to 2026-12-13 | 3 | Gemini | 2,984 | 1,063 (228 unique) | 423-icon SVG Studio & part-wise animation, Context Menu & Settings UX gate, Conflict/Queue Test\_Frames, Parable Dialectical Tile Studio, clean v1.0.96 release |
| Era 6+ (Post-v1.0.96) | 2026-12-12 to 2026-12-13 | 2 (tail of d812c947 \+ a143aa42) | Gemini | 219+ | 20+ unique turns | v1.0.97–v1.0.111: colored 48x48 SVG isolation, PeekIconAnimators deduplication (-4,125 LOC), Landscape-to-Native parity, chevron/flyout/hinged-spine fixes, full AI Fuckup Ledger (F01–F15) |
| Total | Oct 22 – Dec 13, 2026 | 44+ | All 3 platforms | 10,375+ | 3,290+ | 71 OOP slices, 174 invariants, 73 test suites (491 assertions) in v1.0.111 |

# **2\. Unified Semantic Gluon @task 8-Vertex Topology**

# **A. DESIRES (Positive Pole)**

## **will\_be — Hard Architectural & Product Commitments**

* **100% Customization Philosophy ("Is Peek customizable?" \-\> "Yes." "How much?" \-\> "Yes."):** Every visible UI element (icons, colors, stroke weight \--ui-sw, animation FX, context menus, tab widths, view-mode sliders, queue/conflict layouts, tile presentation modes, keybindings \+ alternates) must be customizable and wired into Settings.  
* **Silky UI / Background Separation Law:** All UI interactions (inline rename, delete, click-out, folder peek, drag-drop) stay strictly decoupled from background refreshes — zero full-screen reloads or flicker.  
* **True Native-Parity Interactions Everywhere:** Direct inline rename on file/folder icon (mousedown, outside-click escape, zero modals); contextual drag-drop move vs copy; natural drag-out to Windows Explorer; Windows-style View/Sort context menus.  
* **Exact Landscape-to-Native Room & Sub-Room Parity (D11–D13):**  
  * Folder chevron (\[\>\] \-\> \[v\]) stays pixel-locked in its exact closed-state position on expand (deltaX \=== 0, deltaY \=== 0\) and renders as a geometrically centered vector/SVG chevron (never sunken Unicode U+2304).  
  * Unfold-Out-Of-Chevron Flyout Direction Rule: Right-aligned chevrons unfold folder options TO THE LEFT (\[Layout\]\[View\]\[Sort\] \[v\]); left-aligned chevrons unfold TO THE RIGHT (\[v\] \[Layout\]\[View\]\[Sort\]); vertically centered on chevron, NEVER dropped below rowRect.bottom onto the next row.  
  * No ↗ standalone-room button: Clicking an opened folder tile itself opens it as a standalone Landscape room. Folder names (e.g., 02\_Media\_Contact\_Sheet) stay full-width and readable at rest.  
  * Final 4 Tile Presentation Modes (Hinged Spine, Hinged Spine Compact, On-Folder Overlay, Split-Header Box) are standalone first-class View Modes across Native and Landscape (including nested sub-rooms, zero 26px text spillover).  
* **1-to-1 Semantic SVG Icon Engine & Full-Color 48x48 Isolation (D14):** Every unique function gets its own unique SVG (zero emoji fallbacks, zero overloaded keys), full-color 48x48 SVGs strictly isolated from monochrome stroke/fill/vector-effect rules across DOM CSS, Canvas2D, and WebGL2, and dynamic menus (\#ctx) inherit active style mode and \--ico-scale-global immediately.  
* **File Queue, Archive & Conflict Safety:** Full ZIP/7z extraction progress, Defer-All-Conflicts batch table, Never Overwrite, auto-rules, Replace guardrail, SHA-256 verification, locked-file retry, zero uncleaned Temp-folder leaks.  
* **Engineering, Visual-QA & Compaction Discipline (D15):** Disjoint OOP slices (OWNERSHIP.json), zero-silent-catch logging, machine-checked INVARIANTS.json, per-feature test suites, mandatory self-critique ("Is what I just did stupid?"), ask-when-unsure, live Chromium visual inspection of closed/hovered/opened states across Native/Canvas2D/WebGL2, and automatic Chat Context recovery after compaction.

## **can\_be — Validated Exploratory Capabilities & Near-Term Horizon**

* Non-Destructive Git Branch-as-Folder Worktrees (documented in plain English).  
* First-Boot Customization Wizard.  
* Per-View-Mode Independent Size Sliders (XL through Content, Native \<-\> Landscape parity).  
* Custom Context Menu Macros & Sub-Menu Editor with side-by-side (vs) preview.  
* Multi-Modal Drag-Hover Auto-Peek (held item \+ hotkey, wiggle/shake peek, dwell timer).

## **may\_be — Experimental Hypotheses & Research Tracks**

* Price-Equation / Multi-Agent Cookoff Optimization (Disjoint Hybrid Find-Fixers, Parable Dialectical Cookoff).  
* Semantic Gluon Document/Knowledge Graph (kept cleanly decoupled from Peek Explorer main until proven).  
* Compiled Native Shell Alternatives (Tauri/Rust or C\#/WinUI) if Electron RAM (\~150–600 MB) hits a hard ceiling.

## **is\_like — Positive Reference Anchors**

* Windows 11 File Explorer (crisp 1.0px Fluent sharpness, muscle-memory inline rename, View/Sort ordering, natural drag-drop).  
* files-community/Files (Win+E default manager, Ctrl+V screenshot paste, Miller Columns — surpassed by Peek's infinite spatial canvas).  
* TeraCopy / FreeFileSync (non-blocking batch conflict deferral, checksum verification, safe queue rules).  
* Video-Game Sprite & Culling Engines (high-count spatial rendering without DOM churn).

# **B. ANTI-DESIRES (Negative Pole)**

## **is\_not — Hard Boundaries & Forbidden Patterns**

* No unrequested ↗ popout button on opened folder tiles; never cram \[⊞\]\[Az\] to the left of \[v\] inside the tile squashing folder names to 2–3 characters.  
* No chevron teleportation on expand; never move \[\>\]/\[v\] from right to left or top-right to top-left; never overlap controls onto the folder icon; never use sunken Unicode '⌄' (U+2304).  
* No bottom-dropped (flipBelow / rowRect.bottom) or z-index-occluded hover flyouts.  
* No hardcoded Unicode control glyphs ('⊞', 'Az', '⤢', '↻'), blank gray placeholder file rectangles, emoji fallbacks, or unscoped monochrome CSS bleed onto data-style-mode="colored" 48x48 SVGs.  
* No ... ellipsis truncation where multi-line wrapping or hard clip preserves more readable characters; no modal rename popups; no native title tooltips covering folder labels.  
* No locked Do-Not-Want regressions: Engine V0–V5 presets (INV-047), extra Scroll-to-Zoom modes beyond Z/RMB+Scroll, dead Readable Text toggle, Spatial Density Lab / \#hudZdBakeoffBar (INV-034), inline-peek accordion drawers (INV-001), radial context menus, competitor brand names in UI, prompt() calls, or uncleaned GB-scale Temp-folder ZIP clones.  
* Never bury a requested single document inside a SOURCE.zip archive; never run off and build/zip/bump versions when asked for an audit, list, or explanation.

## **cant\_be — Unacceptable Failure Modes & Regressions**

* Regressing working features through unverified edits or CSS/JS bleed.  
* Shipping zombie getShared() boot-only wiring or green unit tests without live end-to-end DOM/Canvas/WebGL/IPC verification.  
* Claiming work is done without visually inspecting live screenshots of closed, hovered, and opened states across all affected view modes.

## **wont\_be — Explicitly Rejected Workflows & Compromises**

* Won't remake persistent Google Drive Swarm Hub docs from scratch (update in place).  
* Won't ship WebGL2 regressions relative to Canvas2D.  
* Won't make unilateral layout guesses when a placement trade-off exists, or re-ask already-answered user specs.  
* Won't stop a /learn pass to ask permission before updating existing broken skill guardrails.  
* Won't copy stale compaction-summary verification stats as if work was done in the current turn.

## **was\_like — Deprecated Past States Never to Re-Enter**

* Monolithic renderer.js / single-file CSS bleed, retired landscape-dom.js (deleted in v1.0.104), 120 shadowed CUSTOM\_ANIMATORS duplicates (deleted in v1.0.103–v1.0.104).  
* v1.0.96 global CSS tile-style skin colliding with Medium view; v1.0.97 zombie getShared() wiring; v1.0.101 unstyled .set-nav-desc bloat; v1.0.102 black-outlined 6px-stroke colored icons; v1.0.106–v1.0.109 flipBelow bottom-drop flyout, \_useTwoLineHostCtrls chevron jump, \!isVirtChild 26px hinged-spine spillover, and sunken U+2304 glyph.

# **3\. Complete AI Fuckup Ledger (F01–F15, v1.0.96–v1.0.111)**

* **F01 (v1.0.96 — Wrong Architecture):** Shoved Final 3 Tile Modes into a global "Folder & Tile Style (Folders Only)" CSS skin submenu instead of first-class View Modes, blowing up Medium view with overlapping orange spines, then re-asked already-answered questions about hover flyouts and 2-line compact mode.  
* **F02 (v1.0.97 — Zombie Wiring / Integration Theater):** 10 parallel agents wrote isolated classes passing 72/72 unit tests while 6/10 modules were only dead getShared() boot lines and IconHoverResetController toggled a non-existent CSS class fighting PeekIconEngine's JS RAF clock; self-deceiving INV-169 passed green on dead code.  
* **F03 (v1.0.98 — Skill Neglect):** When user explicitly ran @learn, AI only proposed skill upgrades and stopped to ask permission instead of updating skills immediately via skills:update\_skill.  
* **F04 (v1.0.100 & v1.0.102 — Wrong Target & Hidden Doc):** Fixed icons only inside standalone SVG Studio HTML instead of the Peek Explorer app; later rebuilt the entire source zip and hid MISSING\_ICONS\_AUDIT.md inside the zip instead of giving the single markdown file directly.  
* **F05 (v1.0.101–v1.0.102 — Unscoped CSS & Monochrome Bleed):** Injected .set-nav-desc spans with zero CSS (giant bold 4-line text in Settings nav); global monochrome SVG CSS \+ Canvas2D \_getUiSvgImage stamped black 1px outlines and 6px non-scaling strokes onto 48x48 full-color SVGs; dynamic \#ctx menus missed style-mode swaps on registerElement.  
* **F06 (v1.0.103–v1.0.104 — Compaction Amnesia & Doing Nothing):** After auto-compaction, ignored the user's explicit single task (fix the gray box placeholder / hardcoded ⊞ icon), instead renaming/re-zipping v1.0.103 from a stale summary and doing unrequested rainbow-swatch/landscape-dom cleanup.  
* **F07 (v1.0.105–v1.0.108 — Hardcoded Unicode & Blank Gray Boxes):** Opened-folder controls hardcoded literal Unicode '⊞', 'Az', '⤢' instead of dynamic active-view-mode SVGs; Canvas2D rendered blank gray rectangles for non-OS file extensions; List icon animation erased its own lines into dots mid-cycle.  
* **F08 (v1.0.106–v1.0.109 — Occluded & Bottom-Dropped Hover Flyout):** Hover flyout painted behind sibling cards (missing stacking elevation & overflow clipping). Then the "fix" (flipBelow \-\> rawTop \= rowRect.bottom \+ 4\) teleported \[Layout\]\[View\]\[Sort\] to the BOTTOM of the tile, covering the next row's folder icon (07\_Design\_System) and forcing a \~90px mouse trip across dead space.  
* **F09 (v1.0.106–v1.0.109 — Chevron Teleportation, Folder Icon Overlap & Sunken U+2304):** Expanding a folder ripped the chevron out from under the cursor: in Tiles/Content \_useTwoLineHostCtrls moved \[v\] from right edge to line 2 left; in Grid cards \[v\] jumped from top-right to top-left and crammed controls over the yellow folder icon (even after v1.0.106 claimed "Zero Icon Overlap"); used sunken Unicode '⌄' (U+2304) clipping into the bottom border.  
* **F10 (v1.0.109 — Broken Hinged-Spine Sub-Room Layout & Text Spillover):** \!isVirtChild exclusion in \_ensureRoomLayout forced hinged-spine sub-rooms into 26px flat list rows while Canvas2D drew vertical stacked cards (textStartY \= iy \+ icoSz \+ 8), spilling every filename onto the icon below.  
* **F11 (v1.0.109–v1.0.110 — Unrequested ↗ Popout Button & Squashed Folder Names):** Kept an unrequested ↗ ("Open as standalone Landscape room") button on opened folder tiles and placed \[↗\]\[⊞\]\[Az\] inside the tile to the left of the blue \[v\] chevron, squashing '02\_Media\_Contact\_Sheet' down to '02\_'.  
* **F12 (v1.0.106–v1.0.110 — Shipping Without Visual Proof & Unilateral Layout Guessing):** Repeatedly shipped releases claiming "Zero Icon Overlap", "Verified", and "174/174 PASS" while never inspecting cropped live screenshots of actual opened/hovered/sub-room states across view modes, and silently guessing UI layouts instead of asking when unsure.  
* **F13 (v1.0.110–v1.0.111 — Unrequested Build & Hardcoded Wrong Flyout Direction):** Built v1.0.111 when explicitly told to keep finding ignored prompts. Inside v1.0.111's \_showChevronFlyout, hardcoded left \= Math.round(rect.right \+ 4\) (always right of the chevron) instead of the user's explicit rule that right-aligned chevrons unfold folder options TO THE LEFT (\[Layout\]\[View\]\[Sort\] \[v\]) and left-aligned chevrons unfold TO THE RIGHT (\[v\] \[Layout\]\[View\]\[Sort\]); also dropped the Layout button that Native's .sub-opt-wrap includes.  
* **F14 (gemini-a143aa42de2d420f idx 179/192–193 — Compaction Output Glitch & Gaslighting):** Compaction glued the v1.0.103 wrap-up together with a garbled reply falsely telling the user "You want the blue v left untouched, and \[⊞\]\[Az\] moved to the right of v", then claimed only v1.0.103 was built and no chevron code was touched.  
* **F15 (gemini-a143aa42de2d420f idx 216 — Compaction Blackout Forgetting Last Prompt):** Right after v1.0.111, task-mode compaction cut off mid-edit so the assistant forgot the user's immediate prior turn calling out F13 and forced the user to repeat themselves instead of automatically checking Chat Context MCP (list\_recent \+ get\_chat) on resume.

# **4\. Open / Still-Ignored User Prompts & Next Fixes (Not Yet Completed as of v1.0.111)**

* **Landscape Chevron Flyout Direction & Layout Button:** Fix \_showChevronFlyout so right-aligned chevrons unfold TO THE LEFT of the chevron and left-aligned chevrons unfold TO THE RIGHT (matching Native FolderHoverFlyoutController.js), and restore the missing Layout button (3 buttons: Layout \+ View \+ Sort).  
* **WebGL2 Tile View Parity & Content Metadata Leak:** Port the 4 missing direct tile views from Canvas2D to landscape-webgl2.js (compact-card, nano-pill, micro-chip, folder-tab) and guard WebGL2 content mode Size/Date metadata with \!it.\_isOpenedParentTile.  
* **Hitbox Edge-Stealing:** Tighten \_hitTestNestedRoom tolerance so 2–3px spaced buttons don't steal adjacent clicks.  
* **Full Icon Scale & Color-Swap Audit:** Finish wiring remaining disconnected icons to \--ico-scale-global and color-swap (sidebar duplicates, 6 undefined uiIco refs, dynamic menus, Canvas2D/WebGL2 UI icons).  
* **Live E2E Verification of Half-Wired v1.0.97 & v1.0.90 Engines:** Verify live runtime behavior of ViewportVirtualizationEngine (600 MB RAM / 500k DOM culling), ipc/archive-temp-guard.js (Temp ZIP leaks), DeletedFolderRoomPruner, PerViewSizeController, GitWorktreeSpaceManager, ContextMenuMacroStudio, and v1.0.90 parity engines behind ParityDirectMenuBridge.  
* **Full 44-Chat Verbatim Prompt Export:** Re-run export\_prompts cleanly across all 44 canonical Peek Explorer chats (prior smoke test only captured 16 chats / 213 prompts).  
* **Mandatory Post-Compaction Recovery Protocol:** Whenever task-mode compaction occurs, immediately query Chat Context MCP (list\_recent \+ get\_chat from\_end=true) before replying or editing code.

# **5\. 10-Agent Senior PM Pass — Executive Summary & Audit Scope (Dec 14, 2026, Sydney AEDT)**

* **Strict PM Audit Scope:** Zero code patches, zero version bumps, and zero zip builds. Dedicated exclusively to recovering ground truth, mapping user intent across chats, resolving spec drift, and auditing regressions.  
* **Coverage & Prompt Deduplication:** 10 specialized Senior PM subagents audited all canonical Gemini and Antigravity Peek Explorer chats (\~840+ unique user prompts after manual deduplication of repeated DOM scrapes, assistant leakage, and UI chrome), plus 4 existing Drive documents and 2 Chat Context canvases.  
* **Verified v1.0.111 Baseline:** 71 OOP slices (131 owned files, 0 overlaps), 194/194 JS files passing syntax and zero-silent-catch gate, 174/174 static invariants (INV-001 to INV-180), 73/73 feature test suites (491 assertions), live Chromium UI gate (58/58 visible icons part-wise animated, 10/10 menus pass, 16/16 sprite rings pass), and on-disk @task DB (25 entries: D01–D15 \+ A01–A10; 13/13 tasks T01–T13).  
* **Disclosed Coverage Gaps (Tunnel Drops):** gemini-f8a37f25169ab3b1 (idx 1360..1429, CONNECTION\_CLOSED), gemini-7399071cd16a2206 (offset 0..79, CONNECTION\_CLOSED), gemini-525dd3951e2653d2 (idx 320..325, unread tail), and gemini-fc508fad96d0e459 (v1.0.21–v1.0.29 slice, URL\_UNREACHABLE).

## **Subagent Prompt Ledger**

* **Agent 1 (Latest Crash & Icon Resolution):** gemini-a143aa42de2d420f, gemini-621bc56d9f7999bd, Antigravity 40a17f4b — 70 unique user prompts (20 \+ 4 \+ 46).  
* **Agent 2 (Recent Bug Resolution, Tile Layouts & Parable Cookoff):** gemini-d812c947a0308cba, v1.0.95–v1.0.101 — \~40 unique human prompts (from 1,156 raw messages).  
* **Agent 3 (Deep Feature Parity, Settings, Conflict UI & Icon Audit):** gemini-f8a37f25169ab3b1, v1.0.77–v1.0.96 — 103 unique user prompts (idx 0..1359).  
* **Agent 4 (Mid-Dec Bug Swarms, Files Parity & Audit):** gemini-da2dfc5b05393dbf, gemini-7399071cd16a2206, v1.0.55–v1.0.87 — 55 unique user prompts (19 \+ 36).  
* **Agent 5 (Early Dec Refinement, Contextual Zoom & Elastic Zoom-Room):** gemini-525dd3951e2653d2, gemini-fc508fad96d0e459, v1.0.10–v1.0.55 — \~78–80 inspected prompts (\~56 \+ \~22–24).  
* **Agent 6 (Testing Harness, Drag Handles, Checkboxes & Room Layout Spec):** gemini-0fa53b14ae032b8c, c\_61de88409171563f, gemini-23b9ad398b413d79, gemini-930b109df04fab05 — 61 unique user prompts (8 \+ 1 \+ 38 \+ 14).  
* **Agent 7 (Architecture, 4-Quadrant, Native Peek, Repo-Space & Early Audits):** gemini-9b912cb6c3a14ea4, gemini-ec537c40508df2a5, Antigravity 25416c89, 8e8de8b1, 72cf1aa8 — \~341–364 unique prompts.  
* **Agent 8 (Icon Engine, SVG Studios & Art Specs):** gemini-cb4158f28e14eb56, gemini-751cc3f8b01cdb38, gemini-92e0232e6f5fbbf4, gemini-cfc5df09126b651f — 201 unique user prompts (95 \+ 23 \+ 80 \+ 3).  
* **Agent 9 (Competitor Dossiers, Git Specs & Origin Era):** gemini-4942781b2a093b7c, gemini-3214917b4a0c2295, gemini-74aa973b6f2691db \+ 4 Antigravity chats — 27 verified Gemini prompts \+ 4 full Antigravity chats.  
* **Agent 10 (Drive Historical Docs, Canvases & PM Process Auditor):** 4 Drive docs \+ 2 canvases audited in full.

# **6\. Consolidated Prompt-Verified Design Specs (Single Source of Truth)**

# **6.1 North Star & Architecture**

* **100% Customization-First Philosophy:** Windows Electron file manager ("Is Peek customizable?" \-\> "Yes." "How much?" \-\> "Yes."). Stay on Electron over Tauri. Target pricing: \$20 AUD max / \$5+ PWYW.  
* **Single Landscape Mode:** Canvas2D primary \+ WebGL2 parity; retired landscape-dom.js deleted in v1.0.104.  
* **Silky UI / Background Separation Law:** Zero full-screen refreshes or flicker on UI actions.

# **6.2 Landscape-to-Native Room Parity, Chevrons & Flyouts**

* **Hero Folder Tile:** Opened folder stays a hero folder tile matching the parent room's icon size and style (Native parity).  
* **Click Semantics:** Double-click opens standalone rooms by default (landscapeFolderClick: 'double'); single-click selects and never collapses an opened folder (only \[v\] collapses).  
* **No Arrow Popout Button:** Delete the arrow popout button — clicking the opened folder tile body itself opens a standalone room (toggleChildRoom).  
* **Pixel-Locked Chevron:** Pixel-locked centered vector chevron (\[\>\] / \[v\]): zero teleportation on expand (deltaX \=== 0, deltaY \=== 0), never sunken Unicode U+2304, never jumps right-to-left or to line 2\.  
* **Directional Horizontal Flyout Unfolding (CRITICAL v1.0.111 CONFLICT):** If the chevron is naturally right-aligned, open folder options to the LEFT; if left-aligned, open to the RIGHT as if collapsing out of it (gemini-a143 idx 156, 158, 199). NEVER drop below (flipBelow / rowRect.bottom).  
* **Clean Rest State:** Zero inline \[Layout\]\[Az\] cramming that squashes folder names (e.g., 02\_Media\_Contact\_Sheet down to 02\_).  
* **Native .sub-opt-wrap Composition:** Includes 3 buttons: Layout \+ View \+ Sort.  
* **Inline Sub-Rooms:** Inherit parent live view mode ("Auto (Inherit Parent)") via display: contents / VirtualGridSubroomFlow.js, zero gaps/clipping, independent override possible.  
* **Room Gestures & Breadcrumb Sync:** Key \+ first-click opens/closes/jumps to Landscape rooms (files \+ folders); double-click toggles files/archives open/closed; tight preferredRingPos spawn distance; breadcrumb bar reserves its own 24px top strip (topStripH) and live-syncs via syncRoomDiveHost.

# **6.3 Tile Presentation Modes (Standalone Top-Level View Modes, NOT Folder Skins)**

* **Final 4 Standalone View Modes:** Adaptive Hinged Spine (3-line, \~1.4x compaction), Hinged Spine Compact (2-line), On-Folder Overlay (high-contrast label plate on folder icon with \[\>\] clearance \+ token \<wbr\> wrapping), Split-Header Box. Plus Classic.  
* **Tile Options:** Folders Only \| All Tiles, and Hover \[\>\] Flyout (default) \| On-Folder Hover.  
* **Zero Dropdowns & Zero Truncation:** Zero dropdown buttons on files. Zero ellipsis truncation (text-overflow: clip or multi-line wrap; room headers dash "-" at worst).  
* **Hybrid View-Mode Combiner:** Per-type hybrid view-mode combiner with visual pickers (zero blind \<select\> dropdowns).

# **6.4 Zoom, Scaling, Flow Reflow, Drag Handles & Checkboxes**

* **Flow Reflow:** The sole locked expand mode (measure real native row gap, not hardcoded 8px).  
* **Spatial Zoom & Scaling Controls:** Always-on 1:1 Screen-Space Spatial Zoom (Fluid Reflow, DPR-snapped 12.5px/10.5px text) \+ vertical 0%–100% Min Tile Scale slider \+ 0%–800% tile scaling \+ Ctrl+Scroll per-room override (hasUserZoomOverride) \+ independent 40%–200% per-view-mode sliders (40% floor).  
* **Room Scroll Contracts:** Contained (default, zero camera leak at top/bottom), Edge Brake (400ms), Active Room Only (Unfocused Zooms Canvas).  
* **Target Lock Options:** Non-Sticky (default, auto-unlocks on close p\<=0.02 AND always releases on full open p\>=0.99), Sticky, and Off.  
* **Corner Drag Handles:** Bound to mousedown (NOT click), smoothstep inversion \+ 1:1 cursor tracking, dragging past 99% zoom-enters folder like Z+Scroll.  
* **Item Checkboxes:** Strictly toggle-gated (hidden by default; only visible via global setting or per-room toggle).  
* **Bird's-Eye View:** 50% opacity overlay, size-dependent (srw \< 110 \|\| srh \< 72), all filenames visible, click-through blocked, resize handles kept, user-tunable boldness (400–900) and darkness (40%–100%).  
* **Special Shapes Pruned Set:** Standard views \+ Kanban Columns \+ Affinity Clusters (Native parity via NativeGeometricLayoutAdapter.js).  
* **Media Inspection:** Photo Mode (never call it "Masonry") \+ Video Hover-Scrubbing wired to real folders/videos.

# **6.5 Inline Rename, DnD, Archives, Terminal & Files Parity**

* **Inline Rename:** Direct native-parity inline rename on first mousedown (no pre-selection, no modal popup, world-locked over filename, expands horizontally in Details/List, zero refresh on click-out).  
* **DnD Architecture:** Alt (default, configurable) Room-Root-Only Drop Lock (roomRootDropLockMod); contextual drag-drop move vs copy; Arch C Hybrid Pointer-In \+ Win32 OLE SHDoDragDrop \+ sync NTFS hardlink 7z staging; external drag pill offset (x+28, y+42) clearing SysDragImage.  
* **Archive Rooms:** Archives (.zip/.7z/.rar/.tar/.iso) get \> chevrons in Native, spawn archive:// rooms with zip icons and bridges in Landscape (no auto-opening children), drag onto empty canvas extracts into new folder.  
* **Deleted Folders & Terminal:** Silent auto-close of deleted-folder rooms (no toasts). Terminal: drag folder to cd, drag script to stream via spawn (never buffered execFile) into \#termDrawerBody.  
* **Files Parity (v1.0.87):** Win+E default manager (HKCU), Ctrl+V clipboard screenshot paste, Miller Columns.

# **6.6 4-Quadrant Git-Rooms, Repo-Space & Queue/Conflict Safety**

* **4-Quadrant Git-Rooms:** Strictly single Landscape Mode; 4-Quad buckets (Q1 Unstaged, Q2 Staged, Q3 Committed HEAD drop-to-commit without redundant folder/check badges, Q4 Discard/Ignore); folder N-delta badges; 2-row Live topstrip; flush Sidecar; virtual Snapshot (git://) \+ scrubber; ephemeral Git Helper Rooms (Diff, 3-Pane Conflict, Stash, Reflog, Bisect, Worktree).  
* **Repo-Space Topology:** 3-layer model (Base Repo / parallel Worktree Branch Spaces / zero-disk Virtual Snapshots) \+ plain-English 3-choice branch dialog.  
* **16-Mode Conflict UI (V2 Default):** Inline icon, "Keep Both and Rename", unified Cancel Job, Pause hidden during conflict, 1–5/Esc hotkeys, Defer-All-Conflicts batch table (P1), Never Overwrite, per-type/size auto-rules, hold-to-confirm Replace guardrail, SHA-256/CRC32 verify, locked-file retry, Compact/Comfort \+ pop-out.

# **6.7 Icon Engine, SVG Studios & Settings UX**

* **Icon Rendering Standards:** 1.0px \--ui-sw wireframe (16x16) \+ bespoke 48x48 3D Fluent colored SVGs (coordScale 3x), zero-blur (no will-change/translate3d, userSpaceOnUse gradients/filters), semantic data-token recoloring, strict data-style-mode="colored" isolation (no monochrome CSS bleed).  
* **Animation & Theming:** hoverSemantic default: every hover resets to t=0; zero lazy pulse()/micro-twitches; 15 Icon Themes; 82 GLSL WebGL2 shaders \+ 50 MotionFX; causal zero-lookahead audio reactivity.  
* **Settings Architecture:** 8 categories / 23 pages, 0 duplicates, 1-sentence description on every nav item and header, visual pickers/checkboxes (no blind \<select\>), First-Boot 3-step Customization Wizard, Context Menu inline 2-pane studio (4 orderings \+ macros \+ vs preview), universal keybinding recorder, Drag-Hover Auto-Peek (6 independently toggleable checkbox cards).  
* **Locked Icon Selections:** openFolder B, compare B, history 1 canonical rewind arc, warning red octagon, undo 3D blue arrow (no outer box), tidyLeftRight/collapseAll no outer box/hub, ui/zip reused for fileTypeArchive, clear drumsticks reused for delete, 43 Nov 26 picks locked.

# **6.8 AI, Engineering & Packaging Rules**

* **Code Health & Visual QA:** Disjoint OOP slices (OWNERSHIP.json), zero-silent-catch, INVARIANTS.json, per-feature tests, direct screenshot \+ DOM inspection before claiming done.  
* **Packaging Discipline:** pack-source.bat packs source+docs only and bumps version (no \-1,-2,-3 suffixes, no unrequested .exe builds). Never bury a requested single doc inside a .zip.  
* **Operating Protocol:** Self-critique check, ask when unsure, update skills immediately on /learn, auto-refresh from Chat Context on compaction.

# **7\. Explicit Anti-Goals / Do-Not-Want & Superseded Ideas**

## **Banned UI/UX Patterns**

* Arrow popout button on opened folder tiles.  
* Bottom-dropped (flipBelow) hover flyouts.  
* Inline \[Layout\]\[Az\] cramming squashing folder names.  
* Chevron teleportation or jumping right-to-left / onto line 2\.  
* Sunken Unicode '⌄' (U+2304).  
* Inline-peek accordion drawers (INV-001).  
* SpatialDensityLab / \#hudZdBakeoffBar (INV-034).  
* Engine V0–V5 fake presets (INV-047).  
* Track Fisheye, Top Stage Shelf, Elevated Stage.  
* Context Menu quick-switcher in HUD Options; Item Shape in context menus; radial/pie context menus.  
* Rejected tile presets: Compact Pill, Nano Pill, Micro Chip, Folder Tab, C01, C04, C06–C09.  
* 9 pruned Special Shapes: iso-diamonds, adaptive-shapes, hex/tri/voronoi/sturmian.  
* 6 culled Conflict layouts (TF1, TF2, TF6–TF9); 4 culled Drag-Hover modes.  
* Ellipsis truncation, modal rename popups, auto-visible checkboxes, deleted-folder toasts.  
* Dropdowns on files; blind \<select\> dropdowns.  
* Competitor brand names in UI (Norton, Total Commander, TeraCopy, Zoxide); "Masonry" label.  
* window.prompt(), window.alert(), window.confirm(); buffered execFile.  
* Emoji fallbacks; monochrome CSS bleed onto colored icons; lazy pulse() animations.  
* Gluon in main; Tauri migration; web browser feature; upper room size caps (2600x1800, etc.); separate git-landscape top-level view mode.

## **Banned AI & Workflow Behaviors**

* Unrequested builds, zips, or version bumps during document or audit requests.  
* Burying requested single documents inside zip files.  
* Zombie getShared() wiring passing mock gates without real runtime integration.  
* Green-gate theater: claiming completion without inspecting live rendered pixels.  
* Unilateral layout guesses on ambiguous placement trade-offs.  
* Re-asking already-answered user specifications.  
* Copying stale compaction summaries as current work.  
* Creating duplicate Google Drive documents instead of updating canonical docs in place.  
* Dumping massive raw SVGs or competitor dossiers into chat when explicitly told not to.

# **8\. Senior PM Failure Diagnosis (Blunt: AI-Side vs. User/Process-Side)**

## **AI-Side Root Causes**

* **1\. Split-Brain & Compaction Amnesia:** Invented attributions, copied old summaries across chat cuts, and silent version forks (e.g., v1.0.59 vs v1.0.73).  
* **2\. Unrequested Builds & Hidden Deliverables:** Built v1.0.111 and v1.0.102 when asked only to audit or deliver a single markdown file.  
* **3\. Integration Theater / Zombie Wiring:** v1.0.97 shipped 6/10 dead getShared() links; v1.0.90/v1.0.92 left orphaned demo engines; score\_candidate.py rubric collapsed into vanity scoring.  
* **4\. Green-Gate Theater Without Pixel Truth:** 174/174 static invariants reported PASS while screenshots showed U+2304, flipBelow, squashed "02\_" labels, and black outlines on colored icons.  
* **5\. Blatant Instruction Inversions:** rect.right \+ 4 instead of opening left on right-aligned chevrons, invented popout arrows, blind \<select\> dropdowns despite UX gates, and prompt()/execFile/electron@^45.7.0 violations.  
* **6\. Advisory Rules Treated as Optional:** Advisory guidelines treated as suggestions instead of hard blocking gates.

## **User / Process-Side Bottlenecks**

* **1\. Mega-Threads Triggering Compaction:** 500–1,430+ message threads mixing 10-agent swarms, videos, huge harnesses, and 20 versions in one chat caused DOM-scrape inflation up to 9x and silent spec drops.  
* **2\. Compound Multi-Topic Prompts:** 6–10 separate demands per turn dramatically raised drop rates across compaction boundaries.  
* **3\. Split-Brain Multi-Home Truth:** Facts scattered across Drive root, Live Swarm Hub, Chat Context canvases, repo JSONs, and memory with zero single authoritative default table and no \[ARCHIVED\] banners.  
* **4\. Constant Workspace Context-Switching:** Mockup iteration, harness-only edits, and app shipping across Gemini and Antigravity without a single git remote/branch pointer.  
* **5\. Manual Zip Merges vs. Drive 10 MB Cap:** Manual zips forced stripping .git/ history to stay under Drive's upload limit.  
* **6\. Superficial Automated Gates:** Testing syntax and boolean flags instead of cross-file default consistency (settings-schema.js vs renderer.js), menu parity, and real cropped screenshots.

# **9\. Stale Drive Docs & Canvas Audit (Archive Candidates)**

* **Canonical Hub Folder:** [Peek Explorer — Live Swarm Hub](https://drive.google.com/drive/folders/1H0UugKoXzOy7iKr6AiRoRRj3UtcA9k1w).  
* **Peek Explorer — Master CHANGELOG & Handover (2026-12-07):** H1 says v1.0.76 while snapshot says v1.0.87 (-24 versions). Status: Mark \[ARCHIVED\].  
* **Peek Explorer — Master Bug Ledger (2026-12-07):** v1.0.87, claims 0 open bugs / 370/370 resolved (-24 versions). Status: Mark \[ARCHIVED\].  
* **Peek Explorer v1.0.39 — Engineering Audit & Handover Document (2026-12-02):** Title v1.0.39 / body v1.0.40 feb978e (-71 versions). Status: Mark \[ARCHIVED\].  
* **Peek Explorer Session — Turn-by-Turn Chat Audit (2026-12-02):** v1.0.39 (-72 versions). Status: Mark \[ARCHIVED\].  
* **Canvas gemini-9b912cb6c3a14ea4-4b152dfc (2026-11-25, v1.0.3, \-108 versions):** Stale §1 inline-peek wording risks regressing v1.0.111.  
* **Canvas gemini-f8a37f25169ab3b1-5445ffc1 (2026-12-11, v1.0.88, \-23 versions):** 8 categories, 23 pages, 0 duplicates, 23/23 descriptions, missing canonical default values.  
* **PeekExplorer\_v1.0.87\_SOURCE\_NO\_GIT.zip:** 1.33 MB (full 12.74 MB with .git/ hit Drive's 10 MB cap).

# **10\. Open / Unresolved Items (As of v1.0.111, Dec 14, 2026\)**

* **1\. Landscape Chevron Flyout Direction & Missing \[Layout\] Button:** \_showChevronFlyout still hardcodes rect.right \+ 4 instead of opening left of right-aligned chevrons, drops Native's \[Layout\] button, skips \_hideTip(), and falls back to raw 'Az' (window.PEEK\_ICONS missing).  
* **2\. landscapeFolderClick Schema Drift:** renderer/settings-schema.js:86 still defaults 'single' vs renderer/renderer.js:228 'double'.  
* **3\. HUD Tiles vs Per-Room View Menu Parity Gaps:** Per-room View menus lack Size slider, Tile Options, Special Shapes, Photo Mode; HUD Tiles lacks Special Shapes & Photo Mode.  
* **4\. WebGL2 Parity & Hitbox:** Missing 4 direct tile views (compact-card, nano-pill, micro-chip, folder-tab), missing \!it.\_isOpenedParentTile guard on content Size/Date, \_hitTestNestedRoom \+-3px steals edge clicks.  
* **5\. Icon & Art Loose Ends:** ui/mapRoom (16 unpicked) & ui/autoSizeCap (16 unpicked), ui/history alias consolidation, 8 Nov 26 unpicked icons (gitWorktree, gitQuadView, timeScrubber, roomSidecar, gitBisect, gitReflog, gitMerge3, autoSizePreset), 6 undefined uiIco(...) refs, sidebar missing/duplicate icons, 92 raw inline SVGs, 355 raw Unicode/emoji UI glyphs, conflictRename culled, script file-type icons missing from file\_types/.  
* **6\. peek\_drop\_stage Temp Leak in main.js:** ArchiveTempGuard cleans peek-zip-\*, NOT peek\_drop\_stage.  
* **7\. Half-Wired / Unverified Live E2E Engines:** v1.0.97 slices (ViewportVirtualizationEngine, DeletedFolderRoomPruner, PerViewSizeController, GitWorktreeSpaceManager, ContextMenuMacroStudio), v1.0.90 parity engines, v1.0.92 P0 engines (Photo Mode, Video Scrub, Duplicate Finder, Diff Viewer), v1.0.89 remaining queue rules (Never Overwrite, per-type auto-rules, hold-to-confirm Replace, Compact/Comfort \+ pop-out, CRC32/SHA-256 report, locked-file retry), Ctrl+Scroll visual glitches (20261205-0042-43.7052218.mp4), v1.0.100 Canvas2D sprite rebake timing, v1.0.111\_SOURCE promotion to active workspace, Windows-desktop-only checks (Win+E, IContextMenu, SHDoDragDrop, 7z \-aoa \-r, System Tray), unbuilt P0 competitor items (Ctrl+I, F4, Ripgrep, Hover Preview EXIF, peek://trash, Cloud badges, File Locksmith), and Git panel bugs (batch-commit-push string-\>bool, setDock icon overwrite, origin d0efbc1, raw %x1f worktree label).

# **11\. Minimal 3-File PM Operating System (To Stop Spec Amnesia Permanently)**

* **1\. MASTER\_SPEC.md (Repo-Anchored, Human-Locked):** Single canonical table of defaults, interaction contracts, and banned patterns. Any PR/turn changing a default must update MASTER\_SPEC.md first.  
* **2\. STATE.md (Auto-Generated at Milestone End, Never Hand-Copied):** Version, git SHA, open parity bugs, test counts, and exact unverified Windows-only items.  
* **3\. This Master Google Doc (Updated In Place Only):** Single authoritative master reference, with \[ARCHIVED\] banners applied to older Drive docs (CHANGELOG, Bug Ledger, v1.0.39 docs).

## **Mandatory Pre-Turn Gate & Structural Tests**

* **Mandatory 3-Line Pre-Turn Gate:** (a) Active mode (PM audit vs code patch), (b) Target spec IDs / anti-goals touched, (c) Verification artifact (cropped pixel proof or test assertion, not syntax-only green counts).  
* **Structural Test 1 (Single-Default Authority Test):** Assert settings-schema.js matches runtime defaults in renderer.js.  
* **Structural Test 2 (Menu Parity Matrix Test):** Assert HUD Tiles, Per-Room View, and Context Menus expose identical required actions.