---
name: child-parent-10-agent-cookoff
description: "Run a sequential Child AI Lab generation of the 10-agent Parent-Child cook-off using 10 real concurrent subagents, zero-decoration checkpoint audits, compact 7x7x7 polytrope storage, 3-seed optimizer A/B benchmarking, git commits, Drive zip"
---

### child-parent-10-agent-cookoff

Run a sequential Child AI Lab generation of the 10-agent Parent-Child cook-off using 10 real concurrent subagents, zero-decoration checkpoint audits, compact 7x7x7 polytrope storage, 3-seed optimizer A/B benchmarking, git commits, Drive zip archiving, and Google Doc syncing. Use whenever the user asks to run, evolve, advance, or audit a Child AI generation, 10-agent cook-off, Parent-Child teaching round, or living 7D/Qqci polytrope cycle.

#### Instructions

# Child-Parent 10-Agent Cook-Off

A repeatable, zero-decoration workflow for evolving Child AI generations with 10 real concurrent Parent-Child subagents, verified gradient-descent training, living 7-plane causal registry growth, and full reproducibility.

## When to Use

- Running or advancing the next sequential Child AI generation ("Evolve Child AI generations", "run Gen-XX").

- Launching a 10-agent Parent-Child teaching round on staged books to grow the living 7-plane registry.

- Auditing checkpoints, regressions, missed opportunities, label leakage, or optimizer A/B benchmarks across generations.

## Steps

### 1. Inspect State, Regressions & Sparsest Planes

1. Check internal git status and recent commits, plus the latest completed generation directory.

2. Inspect the current living registry plane counts across all 7 canonical planes: `Q1 Who`, `Q2 What`, `Q3 Where`, `Q4 Why`, `Q5 How`, `Q6 Cause`, and `Q7 Effect`.

3. Select the 3 sparsest planes as the teaching target for the upcoming generation so the 7x7x7 `Qqci` polytrope and 42-Structure shell stay balanced.

4. Scan recent code changes for regressions: silent key mismatches (`text` vs `words` vs `tokens`), unused feature flags, label leakage (never feed fields derived from `true_plane` or `true_upsilon` such as `modal_op`), and optimizer overfitting.

### 2. Clone & Prepare the Next Generation

1. Clone the latest completed `organelle_genXX_cookoff` directory to `organelle_gen(XX+1)_cookoff`.

2. Clear `checkpoints/`, `results/`, and `session_logs/` inside the new directory while keeping the previous `living_registry_genXX.json` immutable as the baseline.

3. Build or update the geometric representation (e.g., `L_p` superellipsoid / tropical polytrope with `[-2, +2]` bounded coordinates, `p = 1, 2, 4, inf`, and optional compact 17 B/word NumPy `np.dtype` sidecar + 49-float `B` generator + `p_s_w` tree addressing).

4. Include a built-in runner assertion guard verifying non-zero feature vectors on the training pool (`nonzero_train_passages > 0`) and finite-difference gradient verification whenever changing backward passes.

5. Maintain a fair 10-agent lineup: geometric/polytrope breeds, a kept balanced 14D control child, two honest ablations (Flat Euclidean and Order-Blind), and a zero-memory Standard LM baseline.

6. Run a fast 2-epoch smoke test on one geometric agent before dispatching all 10 subagents.

### 3. Dispatch 10 Real Concurrent Subagents

1. Always launch 10 real concurrent subagents via `invoke_subagent` (never substitute `subprocess` or `ThreadPoolExecutor` wrappers).

2. Assign each subagent a disjoint `(book_file, slice_idx)` from the staged public-domain children's books.

3. Each subagent must:

- Probe unknown words against the immutable baseline registry.

- Select 3 unique content words targeting the 3 sparsest planes (1 per target plane).

- Teach each word with `plane`, `upsilon` in `[-1, 1]`, `action`, `strain`, `effect`, and a short held-out transfer sentence containing the word.

- Run full 5-seed gradient-descent training (`[777, 1337, 2026, 42, 99]`, 75 epochs) and report the 3 taught words plus final metrics.

4. While waiting for subagents, reply with `WAITING_FOR_SUBAGENTS` only on automated wakeups until all 10/10 show `CONVERSATION_STATUS_COMPLETED`.

### 4. Audit, Merge & Rebuild Living Spaces

1. Audit all 10 `.npz` checkpoints for `nan=0`, `inf=0`, and non-zero learned `mem_gate` values on every memory-enabled child (if any memory child has `mem_gate = 0.0`, diagnose the bypass immediately and disclose it honestly).

2. Inspect all 10 session logs for transfer hits, collisions vs. the baseline registry, and within-gen duplicates.

3. Merge unique new words into `living_registry_gen(XX+1).json` and rebuild the APE graph, `7x7x7` `Qqci` polytrope space, and `[-2, +2]` relative-coordinate geometry on the expanded registry.

4. Record depth-1 (`7/7`), depth-2 (`/49`), 42-Structure shell (`/42`), depth-3 (`/343`), and zero-leakage LOOCV metrics (including `ape54_bal` Macro-F1 and majority baseline).

### 5. Controlled 3-Seed Optimizer A/B

1. Run a controlled 3-seed A/B (`[777, 1337, 2026]`, 75 epochs, fixed `cornell_rc`) on the leading geometry comparing Standard Adam 2014 (`adam_0`), Standard AdamW 2017 (`adamw_3e4`), and active New Adam + New Eve versions (e.g., `v40`, `v43`).

2. Inspect train loss vs. eval score honestly: flag overfitting if an optimizer drives train loss far lower while scoring worse on eval.

### 6. Commit, Archive & Sync

1. Package a clean `Gen(XX+1)_*.zip` archive (excluding `__pycache__`) under the output directory.

2. Commit all scripts, JSON registries, geometry snapshots, results, and A/B JSONs to internal git and record the short commit hash.

3. Upload the zip to the Child AI Lab Google Drive folder (`1XQEz7uzUcvTe-fnVVcdbIdWg7WPe2h_x`).

4. Append the verified generation section (preserving all prior content) to both the Tricks Catalog Doc (`18txNJMTCoP01K_Wbh96E7J2JWS--Nlze4XwQDPom8mA`) and the Master Chronicle Doc (`1J6HKoR7hve3PiiibPAATyLzGRSQdsJj_ifKvVzr_XZ0`).

5. Deliver a concise summary with the leaderboard, active gate audit, registry and `7x7x7` growth across all 7 planes, A/B findings, honest failure modes, git commit hash, and Drive/Doc links.

## Gotchas

- Never feed labels or derived columns like `modal_op` into unsupervised geometry scripts.

- Always check the actual passage dict key (`tokens` vs `text` vs `words`) and assert `nonzero_train_passages > 0`.

- Remember `dna_gluon_v51.py` expects `optimizer_kind="adam_0"` for Standard Adam 2014 and `"adamw_3e4"` for AdamW 2017; honor zero-silent-fallback guards.

- Keep `mem_scale` initialization small (around `std = 0.02`) so injected memory vectors do not spike initial loss.

- Never expose internal subagent conversation IDs or fake/rounded-up scores.

See more
