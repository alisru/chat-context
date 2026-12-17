---
name: iterative-agent-refinement
description: Iteratively audit, refine, and evolve any project, document, survey, code, or deliverable using a cohort of diverse subagents across multiple generations (Gen 1, 2, 3...n). Use when the user asks to run an iterative agent loop, find flaws and make something better, swarm-critique a project, have agents generate and collectively grade improved options, grade agents to cull weak performers and breed stronger ones, or repeat critique-rewrite-vote cycles until zero failures remain or a target generation n is reached.
---
# Iterative Agent Refinement

Run an evolutionary "find bad things and make this better" loop on any artifact, task, or project using a diverse cohort of subagents. Across generations (Gen 1, 2, 3, ..., n), agents audit the full artifact, propose fixes for every flaw, blindly peer-grade and merge candidate options, get scored on audit quality so weak agents are culled and strong agents are bred, and re-audit the patched artifact until zero failures remain or generation n is reached.

## When to Use

- The user wants a multi-agent critique-and-improve loop on a document, survey, design, codebase, plan, or dataset.
- The user asks to run multiple generations (Gen 1, 2, 3, ..., n) until no failures remain or a target quality threshold is met.
- The user wants agents to both improve the work (propose, blind-vote, and merge better options) and improve themselves (grade agents, cull weak ones, breed stronger replacements).
- High consistency and complete coverage matter, where missing edge cases or silent skipping would hurt the final result.

## Steps

### 1. Define Scope, Target Artifact, and Stopping Rule

Before spawning agents, lock four parameters so every generation stays measurable:

- **Target artifact (v1):** Save a clean, numbered, verbatim corpus of every unit to be audited (questions, sections, requirements, endpoints, or test cases) in a shared workspace or Drive file so every agent evaluates the exact same input.
- **Cohort matrix:** Design a balanced cohort of 3 to 9 distinct personas spanning relevant real-world perspectives (for example, stakeholder roles, user demographics, or technical specialties) crossed with epistemic styles:
  - **Strict Verifier (75M/25F):** Hunts logical flaws, ambiguity, double-barrels, edge-case breaks, and rule violations.
  - **Equilibrium Arbiter (50M/50F):** Balances precision with plain-language usability, removes redundancy, and resolves trade-offs.
  - **Topological Explorer (25M/75F):** Surfaces systemic blind spots, missing coverage, accessibility gaps, and novel structural improvements.
- **Stopping rule:** Set either a **zero-failure convergence target** (0 unresolved `REVISE` or `GAP/ADD` items, or consensus approval above a set threshold) or a **generation cap `n`** (default `n = 3` if unspecified).
- **Genealogy log:** Initialize a JSON tracker (for example `genealogy.json`) recording generation number, active cohort, item-level verdicts, agent fitness scores, culled agents, and bred replacements.

### 2. Run Full-Scope Cohort Audit (Generation k)

Enforce the **Cook-Off Invariant**: every agent in Generation k must evaluate 100% of active items with zero skipping so cross-agent comparisons remain fair.

- Dispatch agents in parallel waves respecting platform concurrency limits (keep active subagents at or below the active cap, typically 5 at once, queuing remaining cohort members into freed slots).
- Require every agent to output structured per-item records:
  - **Item ID and exact current text**
  - **Recorded thinking** (in-persona reasoning)
  - **Verdict:** `APPROVE`, `REVISE`, or `GAP/ADD`
  - **Critique and concrete proposed rewrite** (mandatory whenever the verdict is not `APPROVE`)
- Require each agent to run a deterministic verification script (for example in Python) confirming `audited_count == total_items` before saving and returning its report.

### 3. Grade the Agents, Cull Weak Performers, and Breed Replacements

Evaluate how much signal each agent contributed in Generation k so the cohort gets sharper over time:

- **Score each agent** on a transparent fitness rubric combining:
  - **Verification rigor (V):** Caught real defects, inconsistencies, or bugs confirmed by peers or deterministic checks.
  - **Novel utility (U):** Surfaced unique blind spots, missing coverage, or high-value rewrites not caught by others.
  - **Signal-to-noise (S):** Avoided nitpicking, hallucinated rules, or unactionable complaints.
- **Rank and cull:** Sort the cohort by composite fitness score. Cull the bottom 1 to 2 underperforming agents (typically bottom 20-25%).
- **Breed replacements:** Pair top-scoring archetypes (for example top Verifier + top Explorer) to create replacement agents for Generation k+1 that inherit the winning analytical traits while covering the domain/perspective slot vacated by the culled agent. Log the lineage in `genealogy.json`.

### 4. Collate Disputed Items and Build Blind Peer-Grading Ballots

Avoid wasting compute re-arguing items everyone already likes:

- **Lock unanimous wins:** Any item receiving unanimous `APPROVE` from the entire cohort is locked as passing for this cycle.
- **Isolate disputed items:** Collect every item flagged `REVISE` or `GAP/ADD` by at least one agent into a single disputed-items file.
- **Anonymize competing rewrites:** Place competing agent proposals into a **blind ballot** (`Option A`, `Option B`, `Option C`...) while storing the answer key separately so agents score purely on merit with zero self-bias.

### 5. Blind Peer-Grading and `MERGE` Voting

Have the full active cohort independently grade every blind option (zero skipping):

- For each item, every agent submits:
  - `scores`: integer `1` (worse than current) to `5` (publish-ready) for each anonymized option
  - `winner`: single winning option (`A`, `B`, ...) or `MERGE` when combining the best elements of multiple options produces a stronger result
  - `perfected_text`: exact drop-in final wording adhering to the **One Clean Generalisation Rule** (10-20 words, zero parenthetical example lists, global definitions instead of repeated qualifiers)
  - `note`: one-sentence justification
- Aggregate scores deterministically via a script, ranking agents by **peer-only mean score** (excluding self-votes) and adopting either the consensus `MERGE` wording or the highest peer-scored option.

### 6. Patch Artifact, Deduplicate, Verify Build, and Bump Version

- **Sibling Deduplication Check:** Before writing patches, scan all sibling items in the same section/plane to verify a patch does not duplicate an adjacent item or silently drop a previously covered point (**Zero-Drop Preservation**).
- **Semantic Version Bump:** Always increment the release version cleanly (`v1 -> v2 -> v3 -> v4 -> v5 -> v5.1 -> v6`) on every patched artifact and archive prior baselines.
- Run automated validation checks appropriate to the artifact (syntax checks, JSON/schema validation, item counts, style/locale checks, or unit tests).
- Check the stopping rule: if **zero failures remain** OR **generation `k == n`**, stop and present the final artifact, metrics, and lineage summary; otherwise increment `k = k + 1` and return to **Step 2**.

## Gotchas

- **Prevent committee laundry-list bloat:** When merging ideas from multiple personas, never append each persona's specific example in parentheses. Step up one level of abstraction to one clean, universal generalisation (10-20 words).
- **Respect subagent concurrency and thread caps:** Never launch more subagents concurrently than the active limit, and reuse completed subagent threads via follow-up messages across waves and generations instead of creating new threads endlessly.
- **Prevent silent truncation:** Always require a programmatic count check (`len(items) == expected`) before accepting any audit or scorecard.
- **Separate artifact grading from agent grading:** Grade candidate rewrites by blind peer consensus, and rank agents by peer-only mean score and verified defect catch rate.
- **Watch for over-culling and sibling duplication:** Verify after patching that shared requirements were neither deleted everywhere nor accidentally duplicated into adjacent slots.
