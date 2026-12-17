---
name: feature-ux-design-gate
description: "Pre-implementation UX gate separating minimal fixes (copy Native verbatim, zero unrequested UI) from net-new studios/editors (visual pickers, inline editors, full hierarchy). Use before writing any UI, Settings page, menu, toolbar control,"
---

### feature-ux-design-gate

Pre-implementation UX gate separating minimal fixes (copy Native verbatim, zero unrequested UI) from net-new studios/editors (visual pickers, inline editors, full hierarchy). Use before writing any UI, Settings page, menu, toolbar control, or layout code.

#### Instructions

# Feature UX Design Gate

Run this gate before writing UI code so net-new studios ship complete without causing unrequested bloat on small fixes.

## When to Use

- Adding or changing any Settings page, customizer, menu, toolbar button, flyout, or layout.

- Fixing visual/interaction parity against an existing reference view (e.g. Native Mode).

## Mode A: Existing UI Fix / Parity Patch (Minimal Diff)

- **Copy the reference verbatim:** Reuse the existing Native markup, CSS classes, layout geometry, and helper functions. Do not invent new widgets or chrome.

- **Minimal diff only:** If asked to remove button X, only remove button X. Do not add replacement bars, popout icons, extra flyout modes, or unrequested toggles.

- **Single authoritative home:** Never duplicate controls across HUD menus and Settings unless explicitly requested.

## Mode B: New Studio, Editor, or Settings Page (Complete First Pass)

- **Visual preview over blind `<select>` dropdowns:** Render real interactive cards, icons, or checkboxes instead of bare text dropdowns.

- **Inline studio over modal-on-modal:** Build editors directly inside the Settings page instead of leaving the page blank with a popup button.

- **Full hierarchy & lifecycle:** Support creating, renaming, reordering, deleting, duplicating, and resetting items/submenus across every real context (files, folders, empty background).

- **Live end-to-end wiring:** Edits must update the live runtime immediately, not just a preview box.

## Verification Rule

- Inspect cropped screenshots of the changed component and its open interactive states (flyouts, menus, switched presets) via `view_file` before replying.

See more
