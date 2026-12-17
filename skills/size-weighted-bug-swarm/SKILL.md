---
name: size-weighted-bug-swarm
description: Run a 10-agent size-weighted overlapping bug-finding spread across any codebase while following CHANGELOG.md history. Computes file sizes (LOC), partitions the repo into 10 balanced shards with overlap proportional to file size, dispatches 10 agents per turn in 2 parallel waves of 5, deduplicates and corroborates bugs into a master BUG_LEDGER.md/json, and keeps CHANGELOG.md synced. Use when the user asks for a 10-agent bug spread, size-weighted overlapping audit, exhaustive project bug documentation, or changelog-aware multi-agent bug hunting.
---
# Size-Weighted Bug Swarm

Run an exhaustive 10-agent bug-finding spread where every agent's audit scope is balanced by file size (LOC) and adjacent agents overlap proportionally to each file's size, while strictly following `CHANGELOG.md` so fixed bugs are verified against regressions and never re-reported as brand-new discoveries.

## When to Use

- The user asks to run a 10-agent (or N-agent) bug-finding spread across an entire project.
- The user wants agent overlap scaled relative to file size so giant monoliths get deeper overlapping coverage than small modules.
- The user wants all bugs in a project found, corroborated, and documented in a structured Bug Ledger while keeping scheduled or iterative agents aligned with `CHANGELOG.md`.

## Steps

### 1. Changelog-First Session Boot

Before partitioning files or spawning agents, read the project's `CHANGELOG.md`, `HANDOVER.md`, and `INVARIANTS.json` (if present):

- Extract the latest version, recently fixed bugs, locked Do-Not-Want guardrails, and known open backlog items from `CHANGELOG.md`.
- Pass this changelog summary to every bug-hunting agent so they: (a) check whether recently fixed bugs regressed, (b) avoid wasting budget re-proposing rejected features, and (c) focus on unlogged defects.

### 2. Compute the 10-Agent Size-Weighted Overlapping Spread

Run a deterministic script (Python or Node) over all active source files (`.js`, `.ts`, `.py`, `.css`, `.html`, etc., excluding `node_modules` and build output):

- Measure exact line count (`loc`) for every source file.
- **Giant files (above ~2,200 LOC):** Split into `ceil(loc / 2000)` contiguous line-range slices with a size-proportional seam overlap `overlap = clamp(round(loc * 0.08), 60, 450)` on each boundary (~16% total overlap on interior slices).
- **Medium and small files:** Pack into 10 LOC-balanced agent bins (`B01` through `B10`) using greedy Longest-Processing-Time bin packing, then add cross-agent overlap by sharing each bin's largest medium file (180 to 2,200 LOC) with the adjacent bin using a proportional priority seam (`clamp(round(file_loc * 0.25), 30, 350)` LOC).
- Assign diverse epistemic lenses across the 10 agents: Strict Verifiers (75M/25F), Equilibrium Arbiters (50M/50F), and Topological Explorers (25M/75F).
- Verify programmatically that `covered_files == total_files` (100% file and LOC coverage) and save the spread manifest (`bug_spread_10_agents.json`).

### 3. Dispatch 10 Agents in 2 Parallel Waves of 5

Respect platform concurrency caps (5 active subagents at once) while running all 10 agents within a single turn:

- **Wave 1 (`B01` to `B05`):** Dispatch 5 agents in parallel, each reading its exact assigned slice list from `bug_spread_10_agents.json` plus the `CHANGELOG.md` context.
- **Wave 2 (`B06` to `B10`):** Reuse the 5 completed subagent threads via follow-up messages to run the second wave of 5 agents without creating excess threads.
- Require every agent to inspect every assigned slice (zero skipping), run a programmatic count check (`audited_slices == assigned_slices`), and save a structured JSON report containing for each bug: `bug_id`, `file`, `line`, `severity` (`CRITICAL`, `HIGH`, `MEDIUM`, `LOW`), `category` (`crash`, `logic`, `security`, `parity`, `ux`, `memory-leak`, `do-not-want`, `dead-code`), `changelog_status` (`new` or `regression-of-vX`), `description`, and `proposed_fix`.

### 4. Corroborate Overlaps and Build the Master Bug Ledger

Collate all 10 JSON reports deterministically with a script:

- Group defects within the same file and within `+/- 15` lines as corroborated overlap matches.
- Boost confidence (`CORROBORATED` when 2+ overlapping agents independently flag the same defect vs `SINGLE-AGENT`).
- Sort by severity (`CRITICAL` -> `HIGH` -> `MEDIUM` -> `LOW`) and corroboration count.
- Write both a machine-readable `BUG_LEDGER.json` and a clean human-readable `BUG_LEDGER.md` documenting every open bug, its exact file and line, severity, corroboration count, changelog relation, and recommended OOP fix.

### 5. Sync With `CHANGELOG.md`

- Whenever bugs from `BUG_LEDGER.md` are fixed in a release or scheduled run, move them to resolved status in `BUG_LEDGER.json` and append a dated version entry to `CHANGELOG.md` referencing the exact resolved `BUG-###` IDs and new invariant IDs.
- Never rewrite past `CHANGELOG.md` entries; keep it strictly append-only so future 10-agent runs have an accurate historical ledger.

## Gotchas

- Never split files blindly by file count alone; a 10,000-line monolith and a 50-line helper need vastly different audit budgets and overlap widths.
- Never launch more than 5 subagents simultaneously; always execute 10-agent spreads in 2 waves of 5 and reuse existing subagent threads.
- Always run a programmatic coverage check confirming all 10 agents audited 100% of their assigned slices before collating `BUG_LEDGER.md`.
