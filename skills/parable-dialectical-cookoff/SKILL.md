---
name: parable-dialectical-cookoff
description: "Run a 10-agent competitive research, alien-domain invention, and iterative improvement cookoff grounded in dual-axis epistemic polarity (Works-Verified / Masculine vs. Interesting-New / Feminine), geometric-mean Pareto ranking, and the 8-ve"
---

### parable-dialectical-cookoff

Run a 10-agent competitive research, alien-domain invention, and iterative improvement cookoff grounded in dual-axis epistemic polarity (Works-Verified / Masculine vs. Interesting-New / Feminine), geometric-mean Pareto ranking, and the 8-vertex Parable Semantic Gluon matrix. Use when the user asks to run a Parable Dialectical Cookoff, an alien-innovation cookoff, a 10-agent design or algorithm cookoff, or wants competitors, dialectical visionaries, and 75/25, 50/50, 25/75 epistemic-polarity improvers benchmarked on frozen real-world data.

#### Instructions

# Parable Dialectical Cookoff

Run a unified 10-agent competitive research, dialectical alien-domain invention, and iterative improvement pipeline that balances **Epistemic Gender Polarity** - **Works-Verified (Masculine / M pole)** against **Interesting-New (Feminine / F pole)** - across three specialized pods evaluated on a single frozen empirical benchmark:

- **The Competitor Group (Agents 1-5, M-anchored verification builders):** Independent parallel builders competing against a frozen real-world baseline to prove concrete, zero-regression improvements.

- **The Visionary Pod (Agents 6-7, F-anchored alien-domain inventors):** Applies the Dialectical Invention Rule (Near-Neighbour + Retention and Inversion + Alien-Domain Inspiration + Stabilizing Counterweight) to escape local optima.

- **The Improvers (Agents 8-10, Epistemic Polarity Spectrum):** Applies Parable Contradiction Cancellation across the 8-vertex Semantic Gluon topology and breeds winners across three calibrated Works-Verified / Interesting-New ratios (`75M/25F`, `50M/50F`, `25M/75F`).

## When to Use

- The user wants a 10-agent cookoff or alien-innovation sprint to upgrade an algorithm, UI layout system, prompt pipeline, or software feature.

- The user wants genuinely novel breakthroughs empirically proven against frozen real-world data rather than cosmetic tweaks or unverified hype.

- The user asks to combine competitor engineering, dialectical alien-domain invention, epistemic gender polarity (`Works-Verified` vs. `Interesting-New`), and Parable contradiction cancellation.

## Epistemic Gender Polarity & Scoring Model

Every candidate across all 10 agents is scored on two orthogonal epistemic poles rather than a single blurry score:

- **Works-Verified (`W`, 0-100, Masculine / M epistemic pole):** Does it genuinely work under real edge cases? Measures empirical benchmark pass rate, readability/legibility, zero-regression stability, latency/memory discipline, and adherence to locked functional requirements.

- **Interesting-New (`I`, 0-100, Feminine / F epistemic pole):** Does it introduce a genuine generative leap toward the ideal `can_be` north star? Measures structural originality, alien-domain mechanism transfer, delightful expressiveness, and non-trivial capability gain over `is_like` baselines.

- **Geometric Mean Composite (`G_adj`):** Rank primarily by `G_adj = sqrt(W_adj * I_adj)` rather than arithmetic average. Plain addition lets boring safe clones (`95W / 20I`) or broken gimmicks (`20W / 95I`) tie a true breakthrough (`82W / 82I`); the geometric mean strictly rewards candidates where novelty and verification fuse.

- **Epistemic Polarity Profile (`M% / F%`):** Compute `M% = round(100 * W_adj / (W_adj + I_adj))` and `F% = 100 - M%` for every candidate to diagnose whether the run is drifting into sterile over-verification (`M% > 75%`) or fragile novelty (`F% > 75%`).

- **4-Quadrant Semantic Gluon Classification:**

- `PRODUCTIVE` (`can_be -> will_be`, high W + high I): Genuine novel mechanism that works reliably and moves the baseline forward.

- `CONSTRUCTIVE` (`may_be -> is_like`, high W + moderate/low I): Solid incremental hardening or simplification toward a clean familiar control.

- `REDUCTIVE` (`cant_be -> is_not`, falsification/bloat penalty): Over-engineered complexity or fragile claim that fails verification (`I_adj = I * 0.75` for bloat; hard disqualify on `cant_be` breach).

- `REGRESSIVE` (`wont_be -> was_like`, low W + low I): Drifts backward into legacy failure modes or violates `is_not` anti-goals (disqualified or heavily penalized).

## Phase 0: Lock the Ground-Truth Benchmark, Parable Matrix & Epistemic Rubric

Before spawning any agent, materialize the empirical ground truth on disk:

1. **Freeze Real Test Data:** Save a reproducible benchmark dataset and deterministic scorer script on disk containing real inputs, long/hostile edge cases, and automated checks. Never let agents invent toy data to grade themselves.

2. **Measure the Baseline:** Run the current production design or code through the frozen scorer and record exact baseline `W`, `I`, `G_adj`, and `M%/F%` metrics.

3. **Define the 8-Vertex Parable Matrix:**

- `will_be`: Non-negotiable target capabilities for the winning release.

- `can_be`: Concrete mechanisms feasible within current runtime constraints.

- `may_be`: High-upside experimental hypotheses and alien-domain mechanisms to test.

- `is_like`: Proven reference patterns and everyday baselines to match or beat in simplicity.

- `is_not`: Hard anti-goals and failure modes whose violation cancels or penalizes a candidate.

- `cant_be`: Hard invariant ceilings (latency, zero silent catches, accessibility/contrast floors, zero external deps).

- `wont_be`: Explicitly pruned out-of-scope features.

- `was_like`: Legacy patterns and failure modes being superseded.

## Phase 1: Competitor Group + Visionary Pod (7 Parallel Agents)

Spawn 7 independent subagents in parallel (or waves respecting concurrency limits). Give every agent the exact frozen benchmark path, baseline scores, Parable Matrix, epistemic rubric, and a **strictly disjoint output path** (e.g. `candidates/agent_01_<slug>.js` or `.json`) so parallel runs never collide.

### Competitor Group (Agents 1-5: M-Anchored Works-Verified Specialists)

Each competitor targets a distinct failure mode in the baseline while maintaining high `Works-Verified` discipline (`75M/25F` to `65M/35F`):

- **Agent 1 (Precision & Hygiene Specialist):** Eliminates visual clutter, readability defects, noise, false positives, and duplicate artifacts.

- **Agent 2 (Recency, State & Interaction Specialist):** Grounds live interactive state, responsive transitions, and dynamic workflows (such as expansion modes, active selection, and live feedback).

- **Agent 3 (Structure, Composition & Intent Specialist):** Optimizes information hierarchy, per-type vs. global composition, and user-declared structural anchors.

- **Agent 4 (Graph / Relational / Cross-Context Specialist):** Optimizes multi-entity relationships, hybrid combinations, and cross-type coherence with strict specificity gating.

- **Agent 5 (Balanced Systems Engineer):** Optimizes end-to-end composite `G_adj`, density-to-legibility balance, and runtime performance with clean modular architecture.

### Visionary Pod (Agents 6-7: F-Anchored Interesting-New Dialectical Inventors)

Each Visionary operates at `25M/75F` to `35M/65F` epistemic polarity and must explicitly declare all four Dialectical Invention elements before writing code:

- **Near-Neighbour:** Closest proven mechanism to the goal.

- **Retention & Inversion:** One core primitive retained from the baseline paired with a deliberate inversion of its dominant limiting rule.

- **Alien-Domain Inspiration:** A concrete operational law borrowed from an unrelated domain (optics, cartography, typography, thermodynamics, immunology, acoustics, botany, radar/avionics, origami, etc.).

- **Stabilizing Counterweight:** A concrete mathematical or UX gate preventing the alien mechanism from collapsing on adversarial edge cases.

- **Agent 6 (Structural Alien-Domain Visionary):** Inverts how spatial geometry, density, salience, or visual hierarchy works.

- **Agent 7 (Relational / Interactive Alien-Domain Visionary):** Inverts how items relate, expand, combine across types, or reveal nested information.

Every Phase 1 agent must execute the frozen benchmark script on its candidate and report exact `W`, `I`, `G_adj`, `M%/F%`, Gluon quadrant, and Parable contradiction checks.

## Phase 2: The Improvers - Epistemic Polarity Breeding (3 Parallel Agents)

Inspect all 7 Phase 1 scorecards and real qualitative outputs. Apply **Parable Contradiction Cancellation**: disqualify or penalize any candidate violating `is_not` or `cant_be`, flag over-engineered bloat (`REDUCTIVE`), and log superseded habits under `was_like`.

Feed the surviving Phase 1 winners, exact scores, and remaining failure modes into 3 parallel Improver agents spanning the full epistemic polarity spectrum:

- **Agent 8 (`75M / 25F` - 75% Works-Verified / 25% Interesting-New - Production Hardener):** Anchors on the highest-`W` verified mechanisms from Agents 1-5, grafts the safest high-leverage twist from Agents 6-7, and enforces zero regressions and maximum readability/stability.

- **Agent 9 (`50M / 50F` - 50% Works-Verified / 50% Interesting-New - Dialectical Equilibrium Synthesizer):** Fuses the strongest structural backbone from the Competitor Group with the highest-impact alien-domain law from the Visionaries, using Parable opposition checks to cancel weaknesses from both parents and maximize `G_adj = sqrt(W_adj * I_adj)`.

- **Agent 10 (`25M / 75F` - 25% Works-Verified / 75% Interesting-New - Frontier Alien Breeder):** Pushes the boldest alien-domain invention to its full expressive frontier while keeping only the minimal stabilizing counterweight required to pass `cant_be` gates, testing whether a true paradigm leap beats conservative hybrids.

## Phase 3: Final Judge, Demonstration & Integration

1. **Unified Epistemic Scorecard:** Run all 10 candidates plus the baseline through the exact same frozen benchmark script and output one comparative table listing `W` (Works-Verified), `I` (Interesting-New), `G_adj = sqrt(W_adj * I_adj)`, `M%/F%` polarity, Semantic Gluon quadrant, and Parable anti-goal violations.

2. **Concrete Before-vs-After Proof:** Inspect and show real side-by-side outputs (or live rendered screenshots for UI tasks) of the Baseline vs. the Winning Candidate(s) on the hardest edge cases so improvements are empirically visible.

3. **Production Integration & Verification:** Promote the winning design(s) into the production deliverable or codebase, run all automated tests and visual checks, and confirm zero regressions.

## Gotchas

- Never rank by arithmetic mean `(W + I) / 2` alone; always use the geometric mean `sqrt(W_adj * I_adj)` so safe clichés and broken gimmicks cannot outscore balanced breakthroughs.

- Never let parallel agents edit the same production file; isolate every Phase 1 and Phase 2 contender in its own candidate file until Phase 3 integration.

- Never let agents invent their own test data; all 10 agents must be graded by the exact same frozen benchmark script.

- Always check real qualitative or rendered output alongside numeric scores; a candidate that games metrics while producing unreadable text or broken interactions must be flagged under `is_not` (`REGRESSIVE`) and rejected.

- Do not skip Parable contradiction cancellation between Phase 1 and Phase 2; anti-desires prevent Phase 2 hybrids from inheriting the worst flaws of both parents.

See more
