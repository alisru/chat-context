# Peek Explorer v1.0.88 — Settings Map & Placement Audit

Complete, authoritative map of every Settings category, page, inline studio, and control in Peek Explorer, plus the logical-placement audit results.

## Audit Summary

- **Total Categories**: 8
- **Total Settings Pages**: 23
- **Duplicate Settings**: `0` (verified across all 23 pages; Context Menu quick-switcher previously removed from Landscape HUD `Options ▾` so every setting has a single authoritative home)
- **1-Sentence Descriptions**: Added to all `23/23` left-rail navigation items and all `23/23` page headers
- **Relocations Fixed in This Audit**:
  1. **`Shake-Cluster Pip Spread`** (`#setPipClusterSpread`): Moved from `Behavior & Tools → Mouse & File Ops` to **`Landscape & Rooms → Interaction & Room`** directly below its parent toggle `Off-Screen Room Markers (Edge Lens)`.
  2. **`Room Root Drop Lock Hotkey`** (`#setRoomRootDropLockMod`): Moved from `Behavior & Tools → Mouse & File Ops` to **`Landscape & Rooms → Drop & Drag FX`**, keeping all Landscape room drag-and-drop settings together.

## Quick Index

| Category | Page | Page ID | What Lives Here |
| :--- | :--- | :--- | :--- |
| Appearance & Theme | **Theme & Colors** | `theme-colors` | Switch between Light, Dark, or Custom themes and tune 18 curated 13-color palettes. |
| Appearance & Theme | **Typography, Window & Tabs** | `typography-window` | Adjust UI density, interface fonts, toolbar labels, title bar paths, and tab strip layout. |
| Appearance & Theme | **Icons & SVG Studio** | `icons` | Customize animated SVG icon FX, motion modes, global icon scaling, and vector stroke weight. |
| Files, Views & Columns | **Display & Thumbnails** | `display-thumbs` | Choose default folder views, thumbnail scaling, row checkboxes, compact spacing, and striping. |
| Files, Views & Columns | **Visibility & Hidden Items** | `visibility` | Control hidden dot-files, protected OS files, filename extensions, and empty drives. |
| Files, Views & Columns | **Columns & Formats** | `columns-formats` | Select Details view columns, date formats, file size units, and folder hover size tips. |
| Navigation & Panes | **Sidebar Sections** | `sidebar` | Toggle which Quick Access, drives, bookmarks, and server sections appear in the left rail. |
| Navigation & Panes | **Panes & Peek Layout** | `panes-split` | Configure inline folder peek layouts, accordion auto-collapse, and split-pane dimming. |
| Navigation & Panes | **Sorting & Live Filter** | `sorting-filter` | Set folder-first vs. mixed sort order and how live search filters behave on navigation. |
| Tags & Color Rules | **Tags & Auto-Color Rules** | `auto-color` | Create wildcard rules that automatically color-tint matching files, folders, and rooms. |
| Landscape & Rooms | **Canvas & Background** | `canvas-bg` | Pick Landscape canvas styles, solid colors, background images, and reactive atmosphere. |
| Landscape & Rooms | **Color Modes & FX** | `color-modes` | Configure live Landscape color modes, depth palettes, weight scales, breathing, and rain FX. |
| Landscape & Rooms | **Room Theme & Glow** | `room-theme` | Set default room frame and floor colors, opacity, ambient glow, focus borders, and color locks. |
| Landscape & Rooms | **Interaction & Room** | `room-behavior` | Tune Zoom Dive, folder click actions, scale floors, Auto-Size presets, Edge Lens, and HUD. |
| Landscape & Rooms | **Drop & Drag FX** | `drop-drag-fx` | Customize drag-and-drop highlight modes, spotlight dimming, tactical reticles, and root drop lock. |
| Behavior & Tools | **Context Menus** | `context-menus` | Design right-click menus with live drag-drop preview, VS compare, submenus, and custom macros. |
| Behavior & Tools | **Mouse & File Operations** | `mouse-ops` | Configure click modes, drag-hover auto-peek, hold-to-rename, copy path, and archive drops. |
| Behavior & Tools | **Favorites Hold-to-Peek (Keys 1 to =)** | `favorites` | Enable number-key (1 to =) hold-to-peek favorite rooms, fade delays, and hover persistence. |
| Behavior & Tools | **External Tools & System Tray** | `ext-tools` | Wire external editor, diff, terminal, Everything search, system tray, Win+E hook, and image paste. |
| Behavior & Tools | **Keybindings** | `keybindings` | Inspect and rebind all 36 navigation, view, tab, drag auto-peek, and Landscape shortcuts. |
| Git & Version Control | **Git Rooms & Branches** | `git-vc` | Manage Git status badges, branch-room switching, worktree storage, tile actions, and auto-fetch. |
| Performance & Config | **Performance & Resource Monitor** | `telemetry` | Toggle background tab auto-sleep and live RAM, heap, and DOM counters in the status bar. |
| Performance & Config | **Backup & Reset** | `backup` | Export or import your full settings archive as JSON, or reset all preferences to defaults. |

## Detailed Settings Directory

### Appearance & Theme

#### Theme & Colors (`theme-colors`)
> Switch between Light, Dark, or Custom themes and tune 18 curated 13-color palettes.

- **Color Theme**: Switch between Light, Dark, or Custom colors
- **Theme Preset**: Load a curated 13-color palette

#### Typography, Window & Tabs (`typography-window`)
> Adjust UI density, interface fonts, toolbar labels, title bar paths, and tab strip layout.

- **UI Density**: Row spacing and padding across views
- **Font Family & Base Size**: Primary interface typeface and base UI size (11–16 px)
- **Per-Element Font Sizes** *(Expander)*: Expandable sub-controls
- **Toolbar Labels**: Show text next to main toolstrip icons
- **Display Full Path in Title Bar**: Show the complete folder path in the window title bar
- **Tab Width Mode**: Follow tab title text, preferred native width, or collapse inactive tabs
- **Tab Width & Strip Height**: Width (48–320 px) and Height (24–48 px)
- **Tab Strip Position & Close Button**: Dock tabs at Top, Bottom, or Left Vertical, and control when tab close buttons appear

#### Icons & SVG Studio (`icons`)
> Customize animated SVG icon FX, motion modes, global icon scaling, and vector stroke weight.

- **Icon & SVG Studio** *(Inline Studio)*: Part-wise animated icon FX, motion modes, hover behavior, and custom SVG editor
- **Global Icon Scale**: Master multiplier applied across all locations (50%–200%)
- **SVG Stroke Weight & Shape Rendering**: Line thickness and anti-aliasing precision for vector icons
- **Per-Location Icon Scales** *(Expander)*: Expandable sub-controls

### Files, Views & Columns

#### Display & Thumbnails (`display-thumbs`)
> Choose default folder views, thumbnail scaling, row checkboxes, compact spacing, and striping.

- **Default View Mode (New Folders)**: Layout applied to folders without a custom view
- **Grid Thumbnails & Fit Mode**: Show image/video thumbnails and choose how they scale in grid cards
- **Display File Icon on Thumbnails**: Show small file-type badge on image/video previews
- **Compact View Spacing**: Decrease space between items in Details and List views
- **Selection Checkboxes & Highlight Style**: Show hover checkboxes and choose Full Row vs. Filename Only highlight
- **Zebra Striping & Grid Lines**: Alternating row tint opacity (1–20%) and separator lines in Details view

#### Visibility & Hidden Items (`visibility`)
> Control hidden dot-files, protected OS files, filename extensions, and empty drives.

- **Show Hidden / Dot-files**: Display hidden files, folders, drives, and .dot entries (e.g. .gitignore)
- **Hide Protected Operating System Files**: Keep $Recycle.Bin and System Volume Information hidden even when hidden files are shown
- **Show File Extensions (.ext)**: Always show filename extensions including known file types
- **Hide Empty Drives**: Hide empty removable or optical drives in This PC

#### Columns & Formats (`columns-formats`)
> Select Details view columns, date formats, file size units, and folder hover size tips.

- **Details View Columns**: Columns shown in Details view
- **Date Format**: Timestamp format in file lists
- **File Size Units**: Binary (1024), IEC (KiB/MiB), or Decimal (1000)
- **Display Folder Size in Tips**: Show file size information in folder hover tips

### Navigation & Panes

#### Sidebar Sections (`sidebar`)
> Toggle which Quick Access, drives, bookmarks, and server sections appear in the left rail.

- **Left Navigation Rail Sections**: Show or hide sections in the left navigation rail

#### Panes & Peek Layout (`panes-split`)
> Configure inline folder peek layouts, accordion auto-collapse, and split-pane dimming.

- **Default Peek Layout (Expanded Folders)**: Layout used when expanding folders inline with ▸
- **Accordion Peek Mode**: Auto-collapse sibling folders when expanding a folder
- **Active / Inactive Split Pane Tint**: Dim inactive pane when split view is open

#### Sorting & Live Filter (`sorting-filter`)
> Set folder-first vs. mixed sort order and how live search filters behave on navigation.

- **Folder Sort Order**: Group folders before files, mix together, or files first
- **Filter Scope & Clear on Navigate**: Filter top-level folder only or include expanded sub-folders

### Tags & Color Rules

#### Tags & Auto-Color Rules (`auto-color`)
> Create wildcard rules that automatically color-tint matching files, folders, and rooms.

- **Filename, Folder & Room Color Rules**: Automatically tint matching files, folders, and Landscape rooms by name or extension (e.g. *.md, *.log, .git, docs, test)

### Landscape & Rooms

#### Canvas & Background (`canvas-bg`)
> Pick Landscape canvas styles, solid colors, background images, and reactive atmosphere.

- **Canvas Style & Background Color**: Picking a color auto-switches style to Custom Solid Color
- **Image Path / URL**
- **Image Fit & Repeat**: How the background image fills, stretches, tiles, or scales
- **React Canvas Atmosphere**: Tint canvas backdrop during Breathing, Disco, or Rain

#### Color Modes & FX (`color-modes`)
> Configure live Landscape color modes, depth palettes, weight scales, breathing, and rain FX.

- **Color Mode**
- **Active Palette**
- **Depth Shift**
- **Weight Scale & Targeting**: Divides Light → Heavy range across the 7 spectrum stops
- **Breathing Pulse Physics** *(Expander)*: Expandable sub-controls
- **Rain Puddle Wave & Ripple Physics** *(Expander)*: Expandable sub-controls

#### Room Theme & Glow (`room-theme`)
> Set default room frame and floor colors, opacity, ambient glow, focus borders, and color locks.

- **Default Room Colors**: Base frame and floor colors for unlocked rooms
- **Floor Opacity**: Transparency of room background surfaces on the Landscape canvas
- **Glow Intensity & Spread**: Brightness and blur radius of the outer ambient glow around rooms
- **Active Focus Border**: Border highlight color for the currently selected Landscape room
- **Closed & Open Folder Tile Overrides**: Override tile colors for collapsed (closed) vs. expanded (open) folder tiles inside rooms
- **Global Room Color Locks**: Prevent automatic Color Modes from overriding room frame or floor colors

#### Interaction & Room (`room-behavior`)
> Tune Zoom Dive, folder click actions, scale floors, Auto-Size presets, Edge Lens, and HUD.

- **Enable Zoom Dive**: Hold Z + Scroll (or Right-Click + Scroll) on tiles to dive into folders and preview files in place
- **Mouse Wheel Inside Rooms**: Mouse wheel inside rooms stays contained to room scrolling (Alt+Scroll or empty canvas zooms)
- **Quick Folder Click Modifier**: Spawns closed room (or jumps if open) on first click; preserves normal range-select once an item is selected
- **Folder Click**: Single-click or double-click to open/close bridged folder rooms
- **Folder [>] Peek Arrow Action**: Action when clicking the inline arrow on a folder row in Landscape
- **Folder Open Action**: Default behavior when opening a folder inside a Landscape room
- **Min Tile Scale Floor**: Minimum relative tile scale when zooming out (0% = shrink freely with camera, 100% = full size)
- **Bird's-Eye Label Boldness**: Font weight for zoomed-out Bird's-Eye room titles and item counts (400 = regular, 700 = bold, 900 = heavy)
- **Bird's-Eye Label Darkness**: Contrast/blackness of Bird's-Eye room labels (40% = soft grey, 88% = crisp dark, 100% = pure black/white)
- **Auto View Change on Scale**: Automatically step down Large icons to Small/List as rooms shrink
- **Auto-Size Preset**: Maximum room dimensions used by Auto-Size Room and Auto-Size All
- **Show-All Huge-Folder Cap**: Maximum room size cap when Auto-Size uses Show All on very large folders
- **Off-Screen Room Markers (Edge Lens)**: Show edge pointers for rooms outside your view, and optionally scatter overlapping clusters when shaking the mouse
- **Shake-Cluster Pip Spread**: Spacing gap between self-organizing Edge Lens pips when shaken apart (2px–48px)
- **Header Badges**: Show folder size/item count or pixel dimensions in Landscape room headers
- **Landscape Renderer Engine**: Choose between crisp Canvas2D vector rendering and hardware-accelerated WebGL2 GPU instancing
- **Landscape HUD Dock Position**: Dock the Landscape toolbar to an edge of the window or let it float freely
- **Compact Landscape HUD Buttons**: Hide text labels on the Landscape HUD toolbar to save space

#### Drop & Drag FX (`drop-drag-fx`)
> Customize drag-and-drop highlight modes, spotlight dimming, tactical reticles, and root drop lock.

- **Drop Reaction Mode**: Visual highlight applied to target rooms and neighbors while dragging files
- **Spotlight Dim Opacity**: How strongly non-target rooms dim during Spotlight drop reaction (10%–75%)
- **Drop Accent Color**: Highlight color for drop target halo, tactical brackets, and border
- **Bracket / Glow Thickness**: Stroke weight for drop target brackets, halo, and perimeter border (1–8 px)
- **Reticle Arm Length**: Length of each L-shaped corner bracket arm in Tactical Reticle mode (10–60 px)
- **Reticle Corner Gap**: Outward offset between the target room border and corner brackets (0–24 px)
- **Reticle Edge Crosshair Ticks**: Draw midpoint targeting ticks along all four edges of the drop target room
- **Dim Non-Target Rooms with Reticle**: Combine Tactical Reticle corner brackets with the Spotlight dim overlay
- **Room Root Drop Lock Hotkey**: Hold while dragging over a room packed with subfolders to target the room's root folder only

### Behavior & Tools

#### Context Menus (`context-menus`)
> Design right-click menus with live drag-drop preview, VS compare, submenus, and custom macros.

- **Context Menu Studio** *(Inline Studio)*: Presets & custom profiles, Files/Folders/Background tabs, drag-drop tree & live preview, VS Compare, custom submenus, custom actions/macros, and More Peek Tools safety net
- **Show Hidden Windows Right-Click Commands**: Include extra Windows context-menu items (normally hidden unless holding Shift + Right-click) inside "Show more options"

#### Mouse & File Operations (`mouse-ops`)
> Configure click modes, drag-hover auto-peek, hold-to-rename, copy path, and archive drops.

- **Click Mode to Open Items**: Single-click or double-click to open files and folders
- **Double-Click Empty Space Action**: Action when double-clicking empty background in file list
- **Hold-to-Rename & Selection Scope**: Click-and-hold row to rename; choose stem vs. full filename selection
- **Confirm Before Moving to Recycle Bin**
- **Hide Folder Merge Conflicts**
- **Copy as Path Format**: Format used by Copy as path in context menu
- **Archive Drop Behavior (.zip / .7z / .rar)**: Ask whether to extract or add when dropping .zip/.7z/.rar archives, or copy/move automatically
- **Drag-Hover Folder Auto-Peek**: 3×2 grid of 6 independently toggleable, freely combinable folder auto-peek triggers with live active-count pill (`#setDragAutoPeekActiveBadge`): **Hotkey / Mouse** (universal keyboard & mouse-button recorder synced with Keybindings), **Hover Delay** (200–1500 ms slider), **Pointer Wiggle** (`Snappy` / `Balanced` / `Deliberate`), **Scroll Wheel** (`Down` / `Up` / `Any`), **Double-Hover** (`Fast` / `Normal` / `Relaxed`), and **Peek Edge Zone** (`Right Edge` / `Corner`)

#### Favorites Hold-to-Peek (Keys 1 to =) (`favorites`)
> Enable number-key (1 to =) hold-to-peek favorite rooms, fade delays, and hover persistence.

- **Enable Hotkey Favorite Rooms**: Hold 1 to = in normal explorer to peek favorite rooms
- **Fade Delay After Key Release**
- **Keep Room Open While Hovering**
- **Favorites Storage**

#### External Tools & System Tray (`ext-tools`)
> Wire external editor, diff, terminal, Everything search, system tray, Win+E hook, and image paste.

- **External Editor Path**: Leave blank for Windows default, or pick an executable
- **External Diff Tool Path**: Leave blank for built-in Compare & Sync, or pick WinMerge / VS Code
- **External Terminal Path**: Leave blank for PowerShell / CMD, or pick wt.exe / pwsh.exe
- **Everything Search CLI / Exe**: Leave blank to auto-detect es.exe, or pick Everything / es.exe
- **Minimize to System Tray on Close**: Wake with Ctrl+Alt+Space
- **Default File Manager Hook (Win+E)**: Register Peek Explorer via per-user HKCU registry as Windows default folder handler (zero admin rights; reversible)
- **Clipboard Screenshot Paste (Ctrl+V)**: Automatically save clipboard screenshots/images into the active folder when pressing Ctrl+V

#### Keybindings (`keybindings`)
> Inspect and rebind all 36 navigation, view, tab, and Landscape keyboard shortcuts.

- **Navigation & Landscape Hotkeys**: Click any hotkey to rebind · Use top search bar to filter (includes **Drag-Hover Folder Auto-Peek** with keyboard + mouse button capture — Right-Click, Middle-Click, Mouse4/Mouse5 — and alternate slot synced live with `Mouse & File Operations`)

### Git & Version Control

#### Git Rooms & Branches (`git-vc`)
> Manage Git status badges, branch-room switching, worktree storage, tile actions, and auto-fetch.

- **Show Git Status Badges**
- **Auto-Convert Repos on Open**
- **What Happens When You Click Another Branch**: Choose how Peek Explorer opens another timeline (branch) of your project.
- **Where Side-by-Side Branch Folders Are Saved**
- **Custom Branch-Spaces Folder**: The folder on your PC where side-by-side branch copies are stored if you chose "One Custom Folder" above.
- **When You Close a Side-by-Side Branch Room**
- **Remember Folder vs. Flat View per Project**
- **Git Tile Action Button Style**: Display action buttons on Git file tiles as adaptive labeled pills, always labeled pills, or compact icons.
- **Git Tile Action Visibility**: Keep Git tile action buttons always visible or reveal them only when hovering over a file tile.
- **Use Shorter Git Tooltips**
- **Check for Remote Updates Automatically (Minutes)**

### Performance & Config

#### Performance & Resource Monitor (`telemetry`)
> Toggle background tab auto-sleep and live RAM, heap, and DOM counters in the status bar.

- **Auto-Sleep Background Tabs & Off-Screen Islands**
- **Show Live RAM / Heap / DOM Counter in Status Bar**

#### Backup & Reset (`backup`)
> Export or import your full settings archive as JSON, or reset all preferences to defaults.

- **Export Settings Archive**: Download all preferences, custom colors, and hotkeys as JSON
- **Import Settings Archive**: Restore preferences from a previously exported settings.json file
- **Reset All Settings to Defaults**: Restore every preference across all Settings pages back to factory defaults (asks before resetting)
