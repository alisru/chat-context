# Peek Explorer v1.0.97 — Settings Location & Navigation Audit

**Audit Scope:** Read-only inspection of `index.html` and `renderer/settings-modal.js`  
**Owner:** Agent-04 (`SettingsNavMetadata.js`, `docs/SETTINGS_LOCATION_AUDIT.md`, `tests/features/SettingsNavMetadata.test.js`)

## 1. Architecture Summary

- **Mount Point (`index.html` lines 127–128):** Settings modal markup is not static in `index.html`; it is mounted dynamically by `renderer/settings-modal.js` into `#settingsBackdrop` / `#settingsModal`.
- **Navigation Structure (`#settingsTreeNav`, lines 687–752):**
  - **8** logical tree groups (`div.tree-group[data-group]`)
  - **26** leaf navigation tabs (`button.tree-leaf-btn[data-page]`)
- **Content Pages (`#settingsContent`, lines 764–2159):**
  - **26** `<section class="settings-page" data-page="...">` sections — exact 1-to-1 parity with the 26 nav tabs (`0` orphaned nav buttons, `0` orphaned pages).
  - **291** static ID'd controls (`input`, `select`, `textarea`, `button`) across all pages, plus dynamically mounted studios (`#peekIconEngineSettingsHost`, `#peekCtxMenuStudioHost`, hotkey rebind table, and Virtual/Smart folder managers).
  - **0** duplicate DOM control IDs across pages.

---

## 2. Complete Settings Tab Inventory (26 Tabs / 8 Logical Groups)

### Group 1: Appearance & Theme (`data-group="appearance"`)

| Tab ID (`data-page`) | Label | 1-Sentence Description (`<= 110` chars) | Controls | Concrete Controls & Containers |
| :--- | :--- | :--- | :---: | :--- |
| `theme-colors` | Theme & Colors | Switch between Light, Dark, or Custom themes and customize 18 curated color palettes. | 17 | `setThemeLight`, `setThemeDark`, `setThemeCustom`, `#customThemePanel`, `setCustomThemePreset`, `setAccentColor`, `setUnselectedFolderColorGen`, `setSelectedFolderColorGen`, `setCustomSelColor`, `setCustomHoverColor`, `setCustomNativeBgColor`, `setCustomTabsBgColor`, `setCustomTabBgColor`, `setCustomActiveTabBgColor`, `setCustomBarBgColor`, `setCustomNavBgColor`, `setCustomStatusBgColor`, `setCustomBorderColor` |
| `typography-window` | Typography & Tabs | Adjust spacing density, interface fonts, toolbar labels, title bar paths, and tab sizing. | 14 | `setUiDensity`, `setFontFamily`, `setFontSize`, `setFontListSize`, `setFontStatusSize`, `setFontTabSize`, `setFontRoomHeaderSize`, `setShowToolbarLabels`, `setFullPathTitleBar`, `setTabWidthMode`, `setTabWidth`, `setTabHeight`, `setTabStripPos`, `setTabClosePolicy` |
| `icons` | Icons & SVG | Scale icons globally or per area and tune vector stroke weight and animated icon effects. | 9 | `setIconScaleGlobal`, `resetIconScalesBtn`, `setSvgStrokeWeight`, `setSvgShapeRendering`, `setIconScaleNative`, `setIconScaleLandscape`, `setIconScaleSidebar`, `setIconScaleToolbar`, `setIconScaleContext`, `#peekIconEngineSettingsHost` |

### Group 2: Files, Views & Columns (`data-group="files"`)

| Tab ID (`data-page`) | Label | 1-Sentence Description (`<= 110` chars) | Controls | Concrete Controls & Containers |
| :--- | :--- | :--- | :---: | :--- |
| `display-thumbs` | Display & Thumbnails | Choose default folder views, thumbnail scaling, row checkboxes, striping, and media previews. | 10 | `setDefaultViewMode`, `setShowThumbs`, `setImageThumbFit`, `setIconOnThumbs`, `setCompactViewOpt`, `setShowChecks`, `setSelectionStyle`, `setZebraStriping`, `setZebraOpacity`, `setGridLines` (+ Tile Presentation, Photo Mode, and Video Hover-Scrubbing cards) |
| `visibility` | Visibility & Hidden | Show or hide dot-files, protected system files, filename extensions, and empty drives. | 9 | `setShowHidden`, `setHideProtectedOsFiles`, `setShowExt`, `setHideEmptyDrives` (+ hidden legacy block: `setAlwaysShowIcons`, `setHiddenRadioHide`, `setHiddenRadioShow`, `setHideKnownExt`, `setRestoreFolderDefaultsBtn`) |
| `columns-formats` | Columns & Formats | Pick Details view columns, date formats, file size units, and folder hover size tips. | 11 | `setShowColDate`, `setShowColType`, `setShowColSize`, `setShowColGit`, `setShowColTags`, `setShowColAttr`, `setShowColCreated`, `setShowColRelPath`, `setDateFormat`, `setSizeUnits`, `setFolderSizeTips` |

### Group 3: Navigation & Panes (`data-group="navigation"`)

| Tab ID (`data-page`) | Label | 1-Sentence Description (`<= 110` chars) | Controls | Concrete Controls & Containers |
| :--- | :--- | :--- | :---: | :--- |
| `sidebar` | Sidebar Sections | Choose which Quick Access, drive, bookmark, cloud, and tag sections appear in the sidebar. | 7 | `setSidebarSecBookmarks`, `setSidebarSecQuickAccess`, `setSidebarSecThisPc`, `setSidebarSecCloud`, `setSidebarSecWsl`, `setSidebarSecDevices`, `setSidebarSecTags` |
| `panes-split` | Panes & Peek Layout | Set default inline folder peek layouts, auto-collapse behavior, and split-pane dimming. | 3 | `setDefaultKidsLayout`, `setPeekAccordion`, `setSplitPaneTint` |
| `virtual-smart` | Virtual & Smart Folders | Create and pin Virtual File Collections and live Saved Search folders in your sidebar. | 2 | `setShowVirtualCollectionsNav`, `setShowSmartFoldersNav` (+ Virtual Collections Studio & Live Smart Saved Search Folders cards) |
| `sorting-filter` | Sorting & Live Filter | Configure folder-first sorting, live filter clearing, structured search, and quick-jump history. | 10 | `setFolderSortOrder`, `setFoldersFirst` (hidden), `setFilterScope`, `setFilterAutoClear`, `setFileListGroupShowCounts`, `setStructuredSearchEnabled`, `setStructuredSearchCaseSensitive`, `setFrecencyHalfLifeDays`, `peekOpenFrecencyJumpBtn`, `peekClearFrecencyBtn` |

### Group 4: Tags & Color Rules (`data-group="tags"`)

| Tab ID (`data-page`) | Label | 1-Sentence Description (`<= 110` chars) | Controls | Concrete Controls & Containers |
| :--- | :--- | :--- | :---: | :--- |
| `auto-color` | Auto-Color Rules | Create wildcard rules that automatically color-tint matching files, folders, and rooms. | 3 | `setAutoColorPattern`, `setAutoColorPicker`, `setAutoColorAddBtn` |
| `annotations-ratings` | Ratings, Notes & Age | Turn on star ratings, Pick/Reject flags, folder notes, Boolean tag queries, and file-age tinting. | 5 | `setFileAgeTintEnabled`, `setFileAgeMaxDays`, `setShowFolderNotesBar`, `setShowRatingsAndFlags`, `peekBooleanTagQueryInp` |

### Group 5: Landscape & Rooms (`data-group="landscape"`)

| Tab ID (`data-page`) | Label | 1-Sentence Description (`<= 110` chars) | Controls | Concrete Controls & Containers |
| :--- | :--- | :--- | :---: | :--- |
| `canvas-bg` | Canvas & Background | Pick Landscape canvas themes, solid colors, custom background images, and reactive atmospheres. | 8 | `setLandscapeBg`, `setCanvasColorPicker`, `setCanvasImageUrl`, `setCanvasImageBrowseBtn`, `setCanvasImageFile`, `setCanvasImageFit`, `setCanvasImageScale`, `setCanvasReactMode` |
| `color-modes` | Color Modes & FX | Configure live room color modes, depth palettes, weight scales, breathing, and rain effects. | 55 | `setRoomPalette`, `setModeSubPalette`, `setInheritShiftMode`, `setWeightMinVal`, `setWeightMaxVal`, `setWeightMaxUnit`, `setWeightScaleCurve`, `setCustomPaletteCopyFrom`, `setGradStart`/`Mid`/`End`/`ApplyBtn`, `setCustomSwatch0..6`, `setCustomElFloor`/`Active`/`ClosedTile`/`OpenTile`, `#setBreathExpander` (9 controls), `#setRainPuddleExpander` (23 controls) |
| `room-theme` | Room Theme & Glow | Set default room frame and floor colors, opacity, ambient glow, focus borders, and color locks. | 13 | `setDefaultFrameColor`, `setDefaultBgColor`, `setRoomBgOpacity`, `setRoomGlow`, `setRoomGlowRange`, `setRoomGlowRangeNum`, `setActiveRoomColor`, `setUseCustomUnselectedFolder`, `setUnselectedFolderColor`, `setUseCustomSelectedFolder`, `setSelectedFolderColor`, `setLockFrame`, `setLockBg` |
| `room-behavior` | Interaction & Room | Tune Zoom Dive, folder clicks, scale floors, Auto-Size presets, Edge Lens, and Landscape HUD. | 26 | `setZoomDiveEnabled`, `setRoomScrollMode`, `setFolderQuickMod`, `setLandscapeFolderClick`, `setLandscapePeekArrowMode`, `setLandscapeFolderOpenMode`, `setMinTileScalePct`, `setBirdEyeFontWeight`, `setBirdEyeFontContrast`, `setAutoViewScale`, `setAutosizePreset`, `setAutoSizeHugeFolderCap`, `setEdgeLensEnabled`, `setEdgeLensShakeScatter`, `setPipClusterSpread`, `setShowRoomPayload`, `setShowRoomDims`, `setLandscapeEngine`, `setHudDockMode`, `setHudCompactIcons`, `setSpecificRoomSelect`, `setSpecificFrameColor`, `setSpecificBgColor`, `setSpecificLockFrame`, `setSpecificLockBg`, `setSpecificResetBtn` |
| `drop-drag-fx` | Drop & Drag FX | Customize drag-and-drop highlight modes, spotlight dimming, target reticles, and root drop lock. | 9 | `setDropReactionMode`, `setDropDimOpacity`, `setDropColor`, `setDropThickness`, `setReticleArmLen`, `setReticleGap`, `setReticleTicks`, `setReticleDim`, `setRoomRootDropLockMod` |

### Group 6: Git & Version Control (`data-group="git"`)

| Tab ID (`data-page`) | Label | 1-Sentence Description (`<= 110` chars) | Controls | Concrete Controls & Containers |
| :--- | :--- | :--- | :---: | :--- |
| `git-vc` | Git Rooms & Branches | Control Git status badges, branch-room switching, worktree storage, tile actions, and auto-fetch. | 12 | `setGitShowBadges`, `setGitAutoConvertRooms`, `setGitBranchSwitchPolicy`, `setGitSpaceLocationMode`, `setGitSpaceCustomRoot`, `browseGitSpaceRootBtn`, `setGitSpaceClosePolicy`, `setGitQuadRememberView`, `setGitCardActionStyle`, `setGitCardActionVisibility`, `setGitCompactGlossary`, `setGitAutoFetchMinutes` |

### Group 7: Behavior & Tools (`data-group="behavior"`)

| Tab ID (`data-page`) | Label | 1-Sentence Description (`<= 110` chars) | Controls | Concrete Controls & Containers |
| :--- | :--- | :--- | :---: | :--- |
| `context-menus` | Context Menus | Customize right-click menus with drag-and-drop ordering, submenus, Windows commands, and macros. | 1 | `setShellMenuExtended`, `#peekCtxMenuStudioHost` (dynamically mounted visual menu editor) |
| `mouse-ops` | Mouse & File Ops | Set click modes, hold-to-rename, drag-hover auto-peek, copy path, archive drops, and batch rename. | 22 | `setClickToOpen`, `setDblClickEmptyAction`, `setHoldRenameEnabled`, `setHoldRenameDelay`, `setRenameSelectScope`, `setConfirmDelete`, `setHideMergeConflicts`, `setPathCopyFormat`, `setArchiveDropAuto`, `#setDragAutoPeekCard` (`setDragAutoPeekTrigHotkey`, `setDragAutoPeekHotkeyBtn`, `setDragAutoPeekTrigHover`, `setDragAutoPeekDelay`, `setDragAutoPeekTrigWiggle`, `setDragAutoPeekTrigWheel`, `setDragAutoPeekTrigReenter`, `setDragAutoPeekTrigHotzone`), `setBatchRenameDefaultCase`, `setBulkImageDefaultFormat`, `setBulkImageDefaultPreset`, `setBatchRenameAutoNumberCollisions`, `peekLaunchBatchRenameBtn` |
| `queue-conflicts` | Queue & Conflicts | Pick conflict dialog styles, defer timing, transfer telemetry, safety checks, and queue hotkeys. | 14 | `setQueueConflictStyle`, `setQueueConflictTiming`, `setQueuePlacement`, `setQueueUiScale`, `setQueueHotkeysEnabled`, `setQueueMediaAutoCompare`, `setQueueRecycleOnReplace`, `setQueueHideReplace`, `setQueueVerifyChecksum`, `peekLaunchFirstBootWizardBtn`, `setTransferSparklineEnabled`, `setTransferSoundOnComplete`, `setTransferSoundOnError`, `setTransferOnCompleteAction` |
| `favorites` | Favorites Hold-to-Peek | Enable number-key hold-to-peek favorite rooms, fade delays, hover locks, and saved room resets. | 4 | `setHotkeyRoomsEnabled`, `setHotkeyFadeDelay`, `setHotkeyKeepHovered`, `setClearHotkeyRoomsBtn` |
| `ext-tools` | External Tools & Tray | Wire external editor, diff, terminal, Everything search, system tray, Win+E, and image paste. | 15 | `setExtEditorPath`, `browseExtEditorBtn`, `setExtDiffPath`, `browseExtDiffBtn`, `setExtTerminalPath`, `browseExtTerminalBtn`, `setEverythingExePath`, `browseEverythingExeBtn`, `setMinimizeToTray`, `setDefaultExplorerBtn`, `setClipImgPaste`, `setClipImgFormat`, `setClipImgPrefix`, `peekOpenDupFinderModalBtn`, `peekOpenDiffViewerModalBtn` |
| `keybindings` | Keybindings | View and rebind all 36 keyboard shortcuts plus optional F3-F8 orthodox file-manager hotkeys. | 5 | `resetAllHotkeysBtn`, 36 dynamic shortcut rebind buttons, `setOrthodoxHotkeysEnabled`, `setOrthodoxShowFKeyBar`, `setOrthodoxInsertToggleAdvance`, `setOrthodoxNumpadPatternSelect` |

### Group 8: Performance & Config (`data-group="performance"`)

| Tab ID (`data-page`) | Label | 1-Sentence Description (`<= 110` chars) | Controls | Concrete Controls & Containers |
| :--- | :--- | :--- | :---: | :--- |
| `telemetry` | Resource Monitor | Toggle background tab auto-sleep and live memory, heap, and DOM counters in the status bar. | 4 | `setAutoSleep`, `setShowStatusTelemetry`, `resBaselineBtn`, `resRefreshBtn`, `#resourceTelemetryPanel` |
| `backup` | Backup & Reset | Export or import your full settings archive as JSON, or reset all preferences to defaults. | 3 | `settingsExportBtn`, `settingsImportBtn`, `settingsResetAllBtn` |

---

## 3. Misplaced, Overlapping, and Cleanup-Flagged Settings

### Misplaced Settings (Recommended Relocations)

1. **Specific Room Customizer in `room-behavior` (lines 1509–1526)**
   - **Controls:** `setSpecificRoomSelect`, `setSpecificFrameColor`, `setSpecificBgColor`, `setSpecificLockFrame`, `setSpecificLockBg`, `setSpecificResetBtn`.
   - **Issue:** Pure per-room color/lock styling sits at the bottom of `Interaction & Room` (`room-behavior`) instead of `Room Theme & Glow` (`room-theme`).
   - **Cleanup:** Move the `Specific Room Customizer` subgroup to `room-theme`.

2. **First-Boot Customization Wizard Launcher in `queue-conflicts` (Card 9)**
   - **Controls:** `peekLaunchFirstBootWizardBtn`.
   - **Issue:** A global onboarding/setup wizard launcher is placed inside `Queue & Conflicts` (`queue-conflicts`), where users looking to re-run setup will not expect it.
   - **Cleanup:** Move to `backup` (`Backup & Reset` / Setup) or a dedicated General/Onboarding card.

3. **Unrelated Utilities & Clipboard Image Paste in `ext-tools` (Cards 6–9)**
   - **Controls:** `setDefaultExplorerBtn`, `setClipImgPaste`, `setClipImgFormat`, `setClipImgPrefix`, `peekOpenDupFinderModalBtn`, `peekOpenDiffViewerModalBtn`.
   - **Issue:** `External Tools & System Tray` mixes external executable paths with built-in utility modal launchers (Duplicate Finder, Diff Viewer), clipboard screenshot pasting, and Windows shell integration (`Win+E`).
   - **Cleanup:** Keep external paths + Tray + `Win+E` in `ext-tools`, move Clipboard Screenshot Paste to `mouse-ops` (File Ops), and group built-in utility launchers (`Duplicate Finder`, `Diff Viewer`, `Batch Rename`) into a clean `File Tools` subgroup.

4. **Batch Rename & Bulk Image Defaults in `mouse-ops` (Card 9)**
   - **Controls:** `setBatchRenameDefaultCase`, `setBulkImageDefaultFormat`, `setBulkImageDefaultPreset`, `setBatchRenameAutoNumberCollisions`, `peekLaunchBatchRenameBtn`.
   - **Issue:** Bulk media conversion and batch rename presets sit at the end of `Mouse & File Ops` alongside click modes.
   - **Cleanup:** Separate into a clearly labeled `Batch Rename & Media Tools` subgroup or dedicated tab if expanded.

5. **Frecency Smart Jump (`Ctrl+J`) in `sorting-filter` (Card 6)**
   - **Controls:** `setFrecencyHalfLifeDays`, `peekOpenFrecencyJumpBtn`, `peekClearFrecencyBtn`.
   - **Issue:** Navigation jump history lives under `Sorting & Live Filter` rather than a navigation/favorites area.
   - **Cleanup:** Acceptable temporarily under `Navigation & Panes`, or move alongside `favorites` if Navigation & Quick Jump are consolidated.

### Overlapping / Duplicate Controls

1. **Folder Colors Split Across `theme-colors` and `room-theme`**
   - `theme-colors` (`#customThemePanel`): `setUnselectedFolderColorGen`, `setSelectedFolderColorGen`.
   - `room-theme` (Card 5): `setUseCustomUnselectedFolder`, `setUnselectedFolderColor`, `setUseCustomSelectedFolder`, `setSelectedFolderColor`.
   - **Recommendation:** Add explicit scope labels ("Explorer List/Grid Folder Colors" vs "Landscape Room Folder Colors") and a cross-link hint so users do not assume one overrides the other.

2. **Hidden Legacy Compatibility Mirror in `visibility` (lines 991–1019)**
   - Hidden container holds `setAlwaysShowIcons`, `setHiddenRadioHide`, `setHiddenRadioShow`, `setHideKnownExt`, and `setRestoreFolderDefaultsBtn`, mirroring `setShowHidden` and `setShowExt`.
   - **Recommendation:** Audit remaining references in `renderer/settings-modal.js` / `settings-schema.js` and remove once bindings are fully migrated.

3. **Hidden Legacy Checkbox in `sorting-filter`**
   - `input#setFoldersFirst` (`display:none`) mirrors `select#setFolderSortOrder`.
   - **Recommendation:** Retire once all consumers read `folderSortOrder` directly.

4. **Drag-and-Drop Split Across Two Groups**
   - `mouse-ops` (`Behavior & Tools`) holds `#setDragAutoPeekCard` (8 controls), while `drop-drag-fx` (`Landscape & Rooms`) holds Drop Target Visual Feedback & Tactical Reticle Options (9 controls).
   - **Recommendation:** Cross-link between `mouse-ops` and `drop-drag-fx` so drag triggers and drag visuals are easy to discover together.

### Nav Copy & Markup Hygiene Findings

1. **Description Length Exceeded (`queue-conflicts`, line 741):** Existing `.tree-leaf-desc` is **125 characters** (exceeds 110-char target). `SettingsNavMetadata.js` replaces it with a crisp **96-character** sentence.
2. **Title / Description Drift:** `virtual-smart` (line 709) and `annotations-ratings` (line 717) have different `title` vs `.tree-leaf-desc` text (`annotations-ratings` `title` is 111 chars). `SettingsNavMetadata.enhanceNavDom()` keeps `aria-description`, `title`, and `.set-nav-desc` synchronized.
3. **DOM Section Ordering Mismatch (`git-vc`):** In `#settingsTreeNav`, `git-vc` is Group #6 (between `landscape` and `behavior`), while in `#settingsContent` `<section data-page="git-vc">` appears at line 2009 (after `keybindings`). Reordering the section keeps search-mode result ordering consistent with the sidebar tree.
4. **Minor Indentation Drift:** Line 740 (`mouse-ops` nav button) and line 1765 (`queue-conflicts` section) have inconsistent indentation in the HTML template literal.
