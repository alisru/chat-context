---
name: evolutionary-feature-tournament
description: Run a multi-generation evolutionary tournament in a single chat using 7 Maker agents and 3 dedicated Cold Kanon Critic agents (Alethekanon for logic and truth, Awwthekanon for empathy, human cost, and healing, and Brothekanon for pointing out absurdity and over-engineering). Extracts all features as nameless effect-only behaviors and blindly grades every effect on Works-Verified and Interesting-New (masculine/feminine epistemic polarity) using a 4-quadrant Semantic Gluon vector audit (Productive, Constructive, Reductive, Regressive) against is-like baselines and ideal can-be trajectories. Use when the user asks to run a tournament, tourney, bracket, or evolutionary cook-off, grade features on works-verified and interesting-new, run an effect-only semantic gluon vector audit with Alethekanon, Awwthekanon, and Brothekanon, detect over-engineered or under-engineered features, or cull weak features and breed stronger next-generation hybrids.
---
# Evolutionary Feature Tournament

Run a generative, multi-round tournament inside a single chat using a **7 Makers + 3 Cold Kanon Critics** architecture (respecting the 10-subagent session cap with zero cross-chat coordination). Maker agents generate `n` divergent items, features are stripped of all names and architectural metaphors into **nameless operational effects**, and three dedicated Cold Kanon Critics - **Alethekanon** (logic and truth), **Awwthekanon** (empathy, human cost, and healing), and **Brothekanon** (pointing out absurdity and over-engineering) - blindly audit every effect using the **4-Quadrant Semantic Gluon** and dual-axis **Works-Verified / Interesting-New** scoring.

## When to Use

- The user wants to run a tournament or bracket where maker agents generate `n` distinct versions per round (for example 7 or 10 different app designs, algorithms, or architectures).
- The user wants to discover novel approaches that actually work, rather than only auditing an existing fixed artifact.
- The user asks to grade features on **Works-Verified** and **Interesting-New** (dual-axis / gendered epistemic scoring) and track epistemic polarity (`M/F`).
- The user asks for an **effect-only Semantic Gluon vector audit** (`is like`, `was like`, `is not`, `can be`, `will be`) with **Alethekanon**, **Awwthekanon**, and **Brothekanon** to catch over-engineering, under-engineering, and regression.
- The user wants top-scoring features extracted, bred, and iterated in subsequent generations while weak features and agents are culled.

## Steps

### 1. Lock Tournament Parameters and Reserve the 7 + 3 Roster

Before launching Round 1, define six parameters and initialize `tournament_genealogy.json`:

- **Ideal `can be` north star:** Write a 1-2 sentence definition of the ideal target product so critics test whether each effect moves toward `can be` or drifts back to `was like`.
- **Round size (`n`):** Default `n = 7` (one per Maker) or `n = 10` (having 3 Makers build a contrasting pair) so all 10 subagent slots fit cleanly in one chat without touching the 3 reserved critic slots.
- **Clean-room rule:** If the user has an existing reference design to withhold from makers, write a clean-room brief containing only the core requirements and keep the reference file strictly for final comparison.
- **7 Makers + 3 Dedicated Cold Kanon Critics (10-slot single-chat architecture):**
  - **7 Makers (slots 1-7):** Diverse builder personas spanning `75M/25F` (Verification-leaning), `50M/50F` (Balanced Equilibrium), and `25M/75F` (Discovery-leaning). Makers build and breed; they never dominate the audit.
  - **3 Cold Kanon Critics (slots 8-10, never used in the Maker phase so they stay 100% cold):**
    - **Alethekanon (Logic & truth - 85M/15F):** Verification blade. Tests whether an effect genuinely works under real-world edge cases, falsifies fragile claims (`Reductive`: `can't be -> is not`), and scores `Works-Verified` ruthlessly.
    - **Awwthekanon (Empathy, human cost & healing - 15M/85F):** Human-cost heart. Evaluates emotional load, dignity, trauma/burnout impact, accessibility, and whether the effect genuinely heals toward `can be -> will be` (`Productive`).
    - **Brothekanon (Pointing out the absurdity of it all - 50M/50F Reality-Check Roast):** Jargon-slayer and over-engineering detector. Reads nameless operational effects and immediately calls out pretentious bloat, unnecessary tabs/modals, and dressed-up normal controls (`is like` / `Constructive` collapse and `Regressive` callouts).
- **Stopping rule:** Target round cap `R` (default `R = 3`) or convergence when top features exceed a target combined threshold (for example `>= 4.3/5` on both axes with `RIGHT_SIZED` fit).
- **Genealogy log:** Save `tournament_genealogy.json` tracking rounds, generated items, nameless effect catalog, blind scores, polarity ratios, gluon workflow diagnostics, promoted features, culled items/features, and bred replacements.

### 2. Generate `n` Divergent Items (Maker Phase, Round `r`)

- Dispatch the 7 Maker agents in parallel waves respecting platform concurrency limits (at most 5 active subagents at once). Leave slots 8-10 completely untouched.
- Require every Maker to produce both a concrete deliverable (such as a standalone interactive prototype, spec, or implementation) and a structured JSON dossier listing its discrete **features/mechanics**.
- Run a deterministic verification script (for example Python plus `node --check` for JS or unit tests for code) confirming every generated item builds cleanly before entering the audit pool.

### 3. Strip All Names and Build the Nameless Effect-Only Ballot

Do not grade whole projects as monoliths, and **never show feature titles or architectural metaphors to the critics**.

- Extract every distinct feature across all `n` items into a numbered effect catalog (`E01, E02, ...`), storing original names, parent item IDs, human-readable prototype names, filenames, and UI locations privately in `blind_key_r{r}.json`.
- **Strip every feature name and metaphor** (such as "Vault", "Dual-Wing", "Weaver", "Guild", "Matrix", "Porch", "Engine") when writing `nameless_effect_ballot_r{r}.json`.
- Describe each entry **strictly by what it does**: the literal user actions, clicks/tabs/screens required, and observable real-world effect, plus a plain-English scenario.

### 4. Cold Kanon Critic Audit (Alethekanon, Awwthekanon, Brothekanon)

Dispatch the 3 dedicated Cold Kanon Critics in parallel against `nameless_effect_ballot_r{r}.json`. Enforce 100% coverage (`len(grades) == total_effects`, zero skipping).

For every nameless effect (`E01`..`Ek`), each Kanon critic outputs:

- **Effect-Based `is like` Workflow Check (Over-Engineering & Absurdity Test):**
  - Look strictly at **what the effect does** and name `is_like_baseline`: the familiar everyday UI control or process it resembles (for example "post privacy settings dropdown", "DM reply button", "event RSVP checkbox").
  - Compare literal workflow complexity (tabs, screens, clicks, new concepts to learn) against `is_like_baseline` (`workflow_delta`: `MORE_COMPLEX_THAN_IS_LIKE`, `MATCHES_OR_SIMPLER`, or `TOO_THIN_FOR_CAN_BE`).
  - **Over-Engineered Rule:** If a single standard dropdown, checkbox, tag, or reply button delivers >= 80% of the same effect with fewer screens or less jargon, flag `engineering_fit: "OVER_ENGINEERED"` and specify `collapse_into`.
- **4-Quadrant Semantic Gluon Trajectory Check (`can be` North Star):**
  - `PRODUCTIVE` (`can be -> will be`, Solution + Active + Inclusive): Uses what it `is not` (real novel effect) and `is like` (intuitive simplicity) while opposing `was like` (legacy traps) until it `can be`.
  - `CONSTRUCTIVE` (`may be -> is like`, Solution + Counteractive + Inclusive): Uses `can be` and `was like` until it `is like` (familiar baseline to simplify/collapse or harden).
  - `REDUCTIVE` (`can't be -> is not`, Problem + Active + Exclusive): Uses `was like` and `can be` opposing `is like` until `it's not` (falsifies fragile gimmicks or unworkable bloat).
  - `REGRESSIVE` (`won't be -> was like`, Problem + Counteractive + Exclusive): Uses `it's not` and `it's like` to oppose `can be` until `it was like` (flags effects drifting backward into legacy noise, stigma, or bureaucracy).
- **Dual-Axis Scores & Verdict:**
  - `works_verified` (`1` to `5`, Masculine/Verification pole): Does this effect genuinely work in real life and hold up under edge cases?
  - `interesting_new` (`1` to `5`, Feminine/Discovery pole): Is the underlying effect genuinely novel toward `can be`, not just a dressed-up `is like` control?
  - `engineering_fit`: `OVER_ENGINEERED`, `RIGHT_SIZED`, or `UNDER_ENGINEERED`
  - `gluon_vector`: `PRODUCTIVE`, `CONSTRUCTIVE`, `REDUCTIVE`, or `REGRESSIVE`
  - `verdict`: `PURSUE`, `ITERATE`, or `CULL`
  - `note`: One sharp in-persona sentence (Alethekanon: logical proof/failure; Awwthekanon: human cost/healing; Brothekanon: blunt absurdity/bloat callout).

Require each critic to run a deterministic Python count check (`len(grades) == total_effects`) before saving its scorecard.

### 5. Compute Adjusted Scores, Polarity, Culls, and Next-Gen Breeding

Aggregate all three Kanon scorecards deterministically via Python:

- **Raw axis means:** Compute mean `W` (`works_verified`) and mean `I` (`interesting_new`) across Alethekanon, Awwthekanon, and Brothekanon for every effect.
- **Gluon Over/Under-Engineering adjustments:**
  - If `engineering_fit == OVER_ENGINEERED` (majority or Brothekanon + Alethekanon agreement), apply a bloat penalty (`I_adj = I * 0.75`) and record the consensus `collapse_into` native control.
  - If `engineering_fit == UNDER_ENGINEERED`, apply a readiness discount (`W_adj = W * 0.85`) and log required hardening mechanics.
  - If `engineering_fit == RIGHT_SIZED`, keep `W_adj = W` and `I_adj = I`.
- **Combined tournament score:** Compute `G_raw = sqrt(W * I)` and `G_adj = sqrt(W_adj * I_adj)`. Rank primarily by `G_adj` (breaking ties by `PRODUCTIVE` share, then `W_adj`).
- **Epistemic polarity ("gendered" profile):** Compute `M% = round(100 * W_adj / (W_adj + I_adj))` and `F% = 100 - M%`.
- **Pursue, Simplify, Cull, and Breed:**
  - **Pursue (`PRODUCTIVE` + `RIGHT_SIZED`):** Promote top-`G_adj` genuine breakthroughs into Round `r + 1`.
  - **Simplify / Harden (`OVER_ENGINEERED` / `UNDER_ENGINEERED`):** Collapse over-engineered effects into their simpler `is like` control and harden thin winners.
  - **Cull (`REDUCTIVE` / `REGRESSIVE` / Bottom tier):** Cut the bottom 25-35% of features and all `REGRESSIVE` anti-patterns.
  - **Breed replacements (within the 7 Maker slots):** Cull the bottom 2-3 Maker personas and replace them in-place via follow-up messages by crossing top `Works-Verified` (`W`) and `Interesting-New` (`I`) lineages, feeding them ONLY the promoted effects and simplified controls.
- Update `tournament_genealogy.json`.

### 6. Iterate Until Convergence and Deliver Plain-English Bracket Showcase

- Repeat Steps 2 through 5 until Round `r == R` or the stopping rule is met.
- Verify all surviving deliverables programmatically.
- Present the final bracket and scorecard using **human-readable prototype names, exact filenames, UI locations, plain-English effects, concrete examples, `is like` comparisons, collapse simplifications, and individual Alethekanon / Awwthekanon / Brothekanon critiques**.

## Gotchas

- **Never leak feature names into the critic ballot:** Strip every label like "Vault", "Dual-Wing", "Weaver", or "Guild" so critics judge strictly what the effect does.
- **Keep the 3 Kanon Critic slots untouched during Maker phases:** Reserve slots 8-10 exclusively for Alethekanon, Awwthekanon, and Brothekanon from Turn 1 so they stay 100% cold inside a single chat.
- **Let Brothekanon break politeness bias:** Standard LLM reviewers are overly polite about fancy architectures; Brothekanon's explicit job is to laugh at absurd bloat and force collapse to simple controls.
- **Do not use plain addition alone for ranking:** Always rank by geometric mean `sqrt(W_adj * I_adj)` so clichés or broken gimmicks lose to novel effects that genuinely work.
- **Rescue winning effects from culled items:** Always grade at the individual effect level so a breakthrough mechanic inside an otherwise flawed prototype survives into the next round.
