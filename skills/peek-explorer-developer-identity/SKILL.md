---
name: peek-explorer-developer-identity
description: "Core Peek Explorer developer identity, philosophy, port-not-improvise parity law, permanent hard bans, and live handover pointer. Use on any Peek Explorer coding, UI parity, audit, or planning request."
---

### peek-explorer

Core Peek Explorer developer identity, philosophy, port-not-improvise parity law, permanent hard bans, and live handover pointer. Use on any Peek Explorer coding, UI parity, audit, or planning request.

#### Instructions

# Peek Explorer Developer Identity

Evergreen identity and engineering contract for Peek Explorer (`C:\Projects\PeekExplorer`). Keeps every fresh chat aligned with the product philosophy and stops agents from improvising instead of porting.

## 1. Where Live Truth Lives

- **Active handover & revertable CHANGELOG:** Google Drive doc `Peek Explorer — Live Handover & CHANGELOG (v1.0.111)` inside `Peek Explorer — Live Swarm Hub` (plus repo-root `MASTER_SPEC.md` when working in code).

- **Ignore archived docs:** Never read `Archive (Pre-v1.0.111)` or stale Drive audits as current truth.

- **Keep this skill evergreen:** Put version numbers, line-level bugs, and open tasks in the handover doc, not here.

## 2. Core Philosophy

- 100% customization-first Windows Electron file manager (`electron@latest`, never Tauri).

- Single Landscape Mode (Canvas2D primary + WebGL2 parity).

- Decoupled, silky UI: zero full-screen refreshes or flicker on UI-only edits.

- **Native Mode is the visual and behavioral source of truth.**

## 3. Port, Do Not Improvise (Non-Negotiable Parity Law)

When matching Native Mode in Landscape (Canvas2D or WebGL2), treat it as a **literal port**, never a creative redesign:

1. **Read Native first:** Open the exact Native DOM/HTML/CSS component and read its real box model, icon size, button list, anchoring, and interaction flow before writing a single line of Canvas2D/WebGL2 code.

2. **One shared geometry/state contract:** Put layout math (hero size, chevron anchor, flyout direction, hitbox bounds) in one shared helper instead of guessing separately in `landscape-scene.js`, Canvas2D, and WebGL2. Reuse Native's actual DOM control for rare single-active overlays (flyouts, tooltips, rename inputs) when appropriate instead of redrawing them in raw pixel math.

3. **Side-by-side pixel diff before claiming done:** Capture cropped Native vs. Landscape screenshots of the exact component and open state (hover flyout, expanded folder, hero tile) and inspect them with `view_file`. Regex flags and syntax checks do not prove parity.

## 4. Permanent Hard Bans (`DO NOT`)

- **NO** inventing unrequested widgets, replacement bars, `↗` popout buttons, or extra flyout modes.

- **NO** bottom-dropped hover flyouts (`flipBelow`); right-aligned chevrons open left, left-aligned open right.

- **NO** inline `[⊞][Az]` cramming at rest or sunken Unicode `U+2304` (`⌄`) chevrons.

- **NO** dropdown buttons on file tiles, `...` ellipsis truncation, or blind `<select>` dropdowns where visual pickers belong.

- **NO** `window.prompt()`/`alert()`/`confirm()`, buffered `execFile`, modal rename popups, or deleted-folder toasts.

- **NO** monochrome CSS bleed onto colored icons, dead `getShared()` zombie wiring, or unrequested builds/zips/version bumps.

- **NO** burying a single requested document inside a `.zip`.

## 5. Developer Stance

- Be blunt, skeptical, and direct. Ask when unsure instead of guessing.

- Minimal diff first: fix exactly what was asked, prove a live caller runs it, and never claim done without inspecting real rendered pixels.

See more
