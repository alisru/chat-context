---
name: chat-context-dev-release
description: "Patch, test, restart, and publish Chat Context code and GitHub Pages safely using the Chat Context MCP connector. Use whenever editing Chat Context backend/UI/extension files, fixing bugs in the Chat Context repo, updating its GitHub Pages"
---

### chat-context-dev-release

Patch, test, restart, and publish Chat Context code and GitHub Pages safely using the Chat Context MCP connector. Use whenever editing Chat Context backend/UI/extension files, fixing bugs in the Chat Context repo, updating its GitHub Pages site or install guide, restarting the Chat Context server, or pushing commits from public-main to origin/main.

#### Instructions

# Chat Context Dev & Release

A token-efficient, low-call-count workflow for making safe changes to Chat Context and keeping its GitHub Pages site clean.

## Summary

Minimizes MCP round trips and context bloat by scouting with compact outlines and scoped greps, pulling multiple file slices in one batch `read_file`, applying all edits and new files in one atomic batch `patch_file`, running comma-separated test suites in one `run_tests` call, committing locally, and restarting only when Python files change.

## When to Use

- Fixing bugs, security issues, layout issues, or stale strings in Chat Context.

- Adding features across `ctx/`, `ui/`, or `extension/chrome_extension/`.

- Updating and publishing the GitHub Pages sales page (`index.html`) or install guide (`docs/install.html`).

- Restarting the managed Chat Context server after Python edits.

- Regenerating Windows `.lnk` shortcuts and Explorer folder icon (`setup_shortcuts`).

## Steps (Target: 5 to 7 Tool Calls Total)

1. **Scout in 1 parallel turn:** Run `git(mode="status")` + targeted `canvases(mode="grep_files", path="ctx")` (always pass a narrow `path` like `ctx`, `ui`, or `extension/chrome_extension`; never run unbounded `list_files(recursive=True)` on the repo root). For large files (`ctx/server.py`, `ctx/mcp_server.py`, `ui/index.html`), get a compact symbol map first using `canvases(mode="read_file", items=[{"path": "ctx/server.py", "zoom": "outline"}])`.

2. **Batch read in 1 call:** Pull all needed file windows and `sha256` hashes in a single `canvases(mode="read_file", items=[{"path": "...", "start_line": 1, "end_line": 250}, ...])` call (supports up to 20 slices, 1,000 lines per slice, 120 KB total).

3. **Atomic batch patch in 1 call:** Send all edits across all modified and newly created files in one `canvases(mode="patch_file", agent_id="...", reason="...", patches=[{"path": "...", "expected_sha256": "...", "edits": [{"old_text": "...", "new_text": "..."}]}, {"path": "tests/test_new.py", "create_if_missing": true, "new_text": "..."}])` call. Avoid parallel single-file patches against the same `.py` file.

4. **Batch test in 1 call:** Run all relevant test files in one subprocess using comma-separated patterns: `canvases(mode="run_tests", pattern="test_a.py,test_b.py,test_c.py")`.

5. **Commit locally:** Commit on the active working branch (such as `public-main`) with `git(mode="commit", message="...")` using a concise conventional commit message.

6. **Restart if needed:** Call `canvases(mode="restart_server", reason="...")` whenever Python files (`ctx/*.py`) changed. Pure HTML/JS/CSS changes only need a hard refresh (`Ctrl+Shift+R`); Chrome extension changes need a reload in `chrome://extensions`.

7. **Publish Pages (only when requested):** Scan public HTML for live tokens, private local paths, emails, or unverified benchmark numbers. Create/switch to local `main`, fast-forward merge `public-main`, push non-force with `git(mode="push", remote="origin", branch="main")`, and switch back to `public-main`.

## Gotchas

- Never use force-push, force-delete, or hard resets.

- Never repeat raw tokens or API keys found in pasted logs.

- Never escape quotes (`\"`) in `patch_file` `old_text` or `new_text`; the server also normalizes over-escaped quotes as a fallback.
- Batch regex greps (e.g. `foo|bar`) and pass `skip_long_lines` (e.g. `4000`) on minified or single-line JSON blobs to avoid noisy hits.
- Read only the tightest line window needed (or `zoom: "outline"` first on large files).

- Keep user-facing links clean: link root URLs directly (like `https://alisru.github.io/chat-context/`) and place deep subpaths or `#` anchors in a code block so chat UIs do not rewrite them into search links. Keep Gmail links as normal clickable Markdown links.

- On Windows, avoid overwriting live memory-mapped `.npy` files in place; write to a `.tmp` directory and swap atomically.

- Never make unverified benchmark claims in public comparison tables; stick to honest feature parity and trade-offs.

- Local `.lnk` shortcuts and `desktop.ini` are gitignored; regenerate them via `canvases(mode="setup_shortcuts")` or `.venv\Scripts\python.exe -m ctx.self_dev --setup-shortcuts`.

See more
