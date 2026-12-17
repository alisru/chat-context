---
name: session-handover-and-boot
description: "Run session boot checks (including DO NOT hard bans and stale doc flags), maintain concise 60-line HANDOVER.md and append-only CHANGELOG.md, and stamp BUILD_MANIFEST.json on releases. Use at the start of a fresh/post-compaction session or w"
---

### session-handover-boot

Run session boot checks (including DO NOT hard bans and stale doc flags), maintain concise 60-line HANDOVER.md and append-only CHANGELOG.md, and stamp BUILD_MANIFEST.json on releases. Use at the start of a fresh/post-compaction session or when closing a release milestone.

#### Instructions

# Session Handover and Boot

Keeps multi-session projects grounded across compactions without bloating normal coding turns.

## When to Use

- Starting a fresh session or resuming immediately after context compaction.

- Closing out a release milestone before packaging a source archive.

## Steps

### 1. Boot Every Session Cleanly

Run `node scripts/session_boot.js` (or inspect directly) to check:

- Current version, git branch/HEAD (if git repo is present), and uncommitted state.

- Locked/in-progress counts in `BACKLOG.json` / `MASTER_SPEC.md`.

- **Active `DO NOT` hard bans** and any `Superseded / Intentionally Removed` items so retired specs never get resurrected.

- Result of static checks (`verify_invariants.js --static` and `verify_boundaries.js`).

- Top lines of `HANDOVER.md`.

Flag any stale external Drive docs or canvases that lag behind the current version so agents ignore them.

### 2. Update `HANDOVER.md` (60 Lines Max)

At milestone end, overwrite `HANDOVER.md` with a crisp snapshot (max 60 lines): current version/commit, pointer to `MASTER_SPEC.md` and `INVARIANTS.json`, active OOP slices, what shipped, and exact next priorities.

### 3. Append to `CHANGELOG.md`

Never rewrite past entries. Append a dated section listing fixed regressions (with invariant IDs), new OOP modules, and raw verification pass/fail counts.

### 4. Stamp `BUILD_MANIFEST.json` on Releases Only

Generate `BUILD_MANIFEST.json` automatically during `RELEASE` mode containing `version`, `git_commit` (or `source_snapshot` when packaged without `.git/`), `built_at`, check pass flags, and SHA-256 hashes of key source files. Confirm `package.json`, UI fallback badges, and `BUILD_MANIFEST.json` match before shipping.

## Gotchas

- Keep `HANDOVER.md` short; put history in `CHANGELOG.md` and `PROPOSALS.json`.

- Never run release packaging during `AUDIT`, `DOC`, or `PATCH` turns.

See more
