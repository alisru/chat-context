---
name: multi-agent-cookoff-release
description: Run a parallel multi-agent codebase cookoff (up to 10 agents) with strict disjoint file ownership, verbatim UI embedding for landing/demo pages, automated Python/JS/TestClient verification, and dual drop-in patch plus full release ZIP packaging. Use whenever the user asks for a 10-agent cookoff, parallel release sprint, or verified software release build.
---
# Multi-Agent Cookoff & Verified Release Workflow

Use this workflow to execute parallel multi-file upgrades, bug-fix sprints, or release cycles without merge collisions, fake UI drift, or silent runtime breakage.

## 1. Scope & Disjoint File Ownership

Before spawning any subagents, map every target file into strictly non-overlapping ownership buckets. Never let two parallel agents edit the same file.

- Assign 1 to 2 core backend modules per backend agent (models, retrieval, analytics, packagers).
- Assign the API router or server wiring (`server.py` or equivalent) to a single dedicated integration agent with explicit function signatures agreed up front.
- Assign each UI surface (dashboard HTML, command center, browser extension scripts) to its own dedicated agent.
- Assign regression tests (`tests/test_vXYZ_features.py`) and version/changelog/manifest bumps to separate dedicated agents.
- Keep final cross-file integration, test execution, landing-page refresh, and ZIP packaging in the orchestrator after all subagents finish.

Each subagent prompt must be self-contained and specify:

- Exact file paths it owns and may modify (and explicit instruction not to touch other files).
- Exact function names, parameters, and return shapes required by sibling agents.
- Requirement to run syntax checks (`python3 -m py_compile` or `node --check`) on every file it edits before finishing.

## 2. Ruthless UI Hygiene & Verbatim Demo Embedding

Keep user-facing interfaces high-signal and never fabricate fake mockups when real UI code exists.

- Separate end-user workflows from developer diagnostics: move health checks, index audits, and stats into a dedicated Diagnostics/Setup view, and delete low-signal debuggers or noisy heuristics rather than hiding them.
- Strip UI chrome, account badges, and boilerplate before extracting summaries, decisions, or open loops from chat transcripts.
- For sales pages, landing pages, or interactive demos, embed the actual verbatim app HTML/CSS inside a responsive-scaled desktop `<iframe srcdoc>` (for example, `1280x700` scaled to fit its container) backed by a small mock `window.fetch` shim, rather than hand-coding approximate mockups that drift from the real app.
- When patching HTML or JS from Python scripts, avoid non-raw triple-quoted strings containing `\n` inside JS literals, escape `</` as `<\/` in JSON embedded inside `<script>` tags, and use `lambda _: repl` in `re.sub` so `\u` sequences are not parsed as regex escapes.

## 3. End-to-End Verification Gate

After all subagents complete, inspect their summaries and run every verification check before packaging. Never ship unverified edits.

- Compile all Python modules: `python3 -m py_compile <pkg>/*.py`.
- Syntax-check all standalone JavaScript files with `node --check <file>.js`.
- Extract every inline `<script>` block from edited HTML files (dashboard, command center, landing page) and run `node --check` on each block.
- Run the full automated test suite (`unittest` or `pytest`) plus any benchmark or eval scripts (`eval_bench.py`).
- Hit every new or modified HTTP endpoint live using FastAPI `TestClient` (or equivalent) to catch missing top-level imports, serialization errors, and HTTP 500s.
- Fix any cross-agent signature mismatches or failures and re-run until 100% green.

## 4. Dual Drop-In Patch & Full Release Packaging

Package every release as two ZIP archives so existing users can upgrade safely without overwriting local databases or user data.

- **Drop-in Patch ZIP** (`<project>_vX.Y.Z_patch.zip`): Include all updated code, UI, extension files, tests, and docs, while strictly excluding `data/`, `*.sqlite*`, `*.db`, `__pycache__/`, `.git/`, and temporary files so user data stays untouched.
- **Full Release ZIP** (`<project>_vX.Y.Z_full.zip`): Include the complete installable project tree (excluding `__pycache__/`, `.git/`, and ephemeral local caches).
- Refresh any companion landing page or sales page with the updated verbatim UI and version number, re-verify its inline JS with `node --check`, and present all output files to the user.
