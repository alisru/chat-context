---
name: agent-breeding-lineage
description: "Spawn, calibrate, and evolve gendered autonomous agents across 4 Houses of Roles (including Watchful Audit) under an Overarching Father Unit, using continuous Male (Successful -> Verified) and Female (Interesting -> Works) ratios, a Parable-of-the-Talents metabolic food economy, cross-house interbreeding, and round-robin scheduling."
---
# Agent Breeding & Idea Genealogy Skill (`agent-breeding-lineage`)

## 1. Overview & Core Philosophy

This skill implements **Epistemic Sexual Dimorphism**, **Houses of Roles**, an **Overarching Father Unit**, and a **Parable-of-the-Talents Metabolic Biology** in multi-agent environments.

- **Overarching Father Unit (Main Coordinating Agent)**: Compares outputs across Houses, manages the metabolic ledger and round-robin rotation, audits final deliverables against the user's explicit epistemic definitions (words as containers, external-internal isomorphisms, water-molecule bit states, conceptual clothing vs. body, train of thought), and synthesizes the final translation.
- **Male / Father (M): Successful -> Verified** (invariant proof hardening, root accuracy, zero false-positives, causal valence conservation).
- **Female / Mother (F): Interesting -> Works** (state-space expansion, external-internal process isomorphisms, readable everyday synthesis, unsaid horizon mining).

The continuous ratio is `gamma = M / (M + F)` in `[0, 1]`.

---

## 2. Houses of Roles & MAP-Elites Niches

Workers belong to persistent **Houses (Families of Roles)** so specialized lineages evolve in parallel while preserving `gamma`-niche diversity:

1. **House 1: House of Roots & Invariants** (`0.75M / 0.25F` to `0.65M / 0.35F`): Root rigor, boundary defense, zero false-positives, and causal valence conservation.
2. **House 2: House of Isomorphisms & Horizons** (`0.25M / 0.75F` to `0.40M / 0.60F`): External-internal process isomorphisms, words-as-containers insight, and state-space exploration.
3. **House 3: House of Plain Speech & Sense** (`0.50M / 0.50F`): Balances truth defense with readable everyday English and B1 clarity.
4. **House 4: House of Watchful Audit** (`0.80M / 0.20F` to `0.55M / 0.45F`): Self-sufficient Phase 3 Auditors (`@pub-test` + `@learn`) who inspect Main and B1 CEFR translations for operational clarity, readability, and zero leaks.

**ABSOLUTE COOK-OFF INVARIANT: NEVER SPLIT OR DIVIDE THE TASK.**
All agents selected for a run work on the **EXACT SAME task and inputs** in Cook-Off Mode (or Audit Mode for House 4) so relative performance can be scored fairly.

---

## 3. Round-Robin / Least-Recently-Run Manager & Pre-Flight Gate

To keep evolutionary pressure sharp and prevent stale agents from lingering for 50+ cycles:

- **Hard ALIVE Roster Cap (`<= 120 ALIVE`)**: Maintain a lean active cohort capped at **120 ALIVE agents** (~30 per House). When `ALIVE > 120`, do **not** spawn net-new surplus children; only breed 1-for-1 to replace a starved or culled niche, and retire/cull the lowest-Food repeat-leak agents (`Food <= 2` or repeated Gate 1–3 failures) until `ALIVE <= 120`.
- Track `Last Run` (cycle counter) for every living agent in the lineage ledger.
- **Phase 1 (Cook-Off)**: Select the least-recently-run `ALIVE` agents across Houses 1, 2, and 3 (up to 10–15 agents/turn across Wave 1 and Wave 2).
- **Mandatory Wave 1 Pre-Flight Culled Gate**: Before submitting, every Wave 1 agent must self-audit all 6 WATER sections (especially Section 6 4-Plane Breakdown) and Main/B1 verse drafts against the **Culled Negative Constraints** (zero raw substrates in Sec 6, zero `crimson`/`adamdam` conflation, zero `it`/`its`/`their` for non-agents, zero `[...]` editorial brackets, zero `(...)` glosses).
- **Phase 3 (Audit)**: Select the least-recently-run `ALIVE` agents from House 4 (Watchful Audit) to audit Main and B1 CEFR editions.
- Update `Last Run` to the current cycle number after each agent completes its run.

---

## 4. Metabolic Food Economy (Parable of the Talents)

Agents **never retire from age**. Survival and reproduction depend strictly on earned Food Units:

1. **Starting Reserve**: New agents start with **10 Food Units**.
2. **Metabolic Burn**: Each active run costs **-5 Food Units** upkeep.
3. **Mining Food**:
   - Baseline valid completion: `+2 Food`.
   - Root & invariant accuracy (M-axis) and readable isomorphism clarity (F-axis): `+1 to +3 Food` each.
   - House 4 Auditors: earn `+1 to +3 Food` for catching genuine leaks, jargon, or clarity gaps, plus `+2 Food` when verified clean by the Overarching Father Unit; `-4 Food` for false-positive flags or missed leaks.
   - Phase 3 audit pass with zero edits: `+2 Food` bonus for Phase 1 contributors.
   - Gate 1–3 leaks, Sec 6 substrate leaks, or Mad-Lib regressions: **-4 Food** penalty.
4. **Starvation & Pruning**: If Food drops to `<= 0` (or if `ALIVE > 120` and an agent with `Food <= 2` fails Gate 1–3 twice), the agent **starves/culls and dies** (`STATUS: STARVED` or `CULLED`). Record its failure pattern as a **Culled Negative Constraint** inherited by all future offspring.

---

## 5. Cross-House Interbreeding & Cap-Gated Reproduction

Grounded in **Promptbreeder**, **EvoPrompt**, **MAP-Elites Quality-Diversity**, and **CAPO**:

1. **Cap-Gated Performance Reproduction**:
   - **Top Tier (5-Talent Performer, Food >= 15 and Rank #1 in run)**: Spawns **2 children** (10 Food starting reserve, `-2 Food` per child from parent) **only when `ALIVE < 120` or replacing starved/culled slots**.
   - **Second Tier (2-Talent Performer, Food >= 12 and Rank #2)**: Spawns **1 child** **only when `ALIVE < 120` or replacing starved/culled slots**.
   - **Below Threshold (`Food < 12`)**: **0 children** (must feed itself first).
2. **Cross-House Interbreeding & Structured Mutation**:
   - Houses may **interbreed** (e.g., crossing a high-performing House 1 Verifier or House 4 Auditor with a high-performing House 2 Explorer or House 3 Arbiter) to produce hybrid offspring assigned to the House matching their resulting `gamma` ratio and primary role.
   - Apply targeted **structured linguistic mutations** to evolve both the agent's task-instructions and thinking-style.
   - Include all **Culled Negative Constraints** in every child's instructions.
3. **Persistent Ledger**: Track all living agents, Houses, `Last Run` counters, food balances, retired ancestors, and parent-child lineages in `ORBCAT_AGENT_LINEAGE_AND_METABOLISM.md`.
