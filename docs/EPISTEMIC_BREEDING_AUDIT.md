# Epistemic Breeding Program Audit & "Wow" Unexpected Events

**Programs Audited:**

1. **Parableic 8-Vertex Word-Cell Breeding Program** — 3 Generations, **30 independent agent runs** (10/gen, mixed 75M/25F, 50M/50F, 25M/75F ratios).

2. **Fractal `7^d` Vector Search & Semantic Chunking Breeding Program** — 6 Generations, **60 independent agent runs** (5 Female / 5 Male role-specialized cohort per generation) + **6 Cherry-Picked Hybrids**.

## 1. How the Epistemic Breeding Program Performed (Quantitative Trajectory)

### A. Fractal SearchBody Evolution (Gen 1 → Gen 6, Single CPU Core, 384-d)

| Generation | Primary Target | Best `Int8` Result | Best `74 B/v` PDX Result | Key Architectural Leap | 
| ----- | ----- | ----- | ----- | ----- | 
| **Gen 1** | 20k–100k baseline | 100k: `0.9260` R@10, `0.906 ms` (`68.6x`) | 15k: `0.9400` R@10, `1.970 ms` | Established `7^d` tree + Barnes-Hut multipoles + VFT ABTT + Duality Chunker. | 
| **Gen 2** | Solve 100k (`0.96+`) | 100k: **`1.0000` R@10, `0.666 ms`** (`118x`) | 100k: `0.9800` R@10, `1.439 ms` | 1-pass global leaf polish (`+0.074` R@10) + Stage-3 vectorized rerank. | 
| **Gen 3** | Scale to 250k–500k `< 1 ms` | 500k: **`0.9830` R@10, `0.985 ms`** (`296.8x`) | 500k: **`0.9910` R@10**, `5.069 ms` (`35.3 MB`) | BnB early stop + per-leaf L2 scan + $O(1)$ epoch dedup + zero-k-means `TropicalMaxPlus`. | 
| **Gen 4** | Break 1,000,000 vectors | 1M: `0.9830` R@10, `1.538 ms` (`259x`) | 1M: `0.9660` R@10, `2.029 ms` (`70.6 MB`) | `uint64` per-leaf Bloom masks (`leaf_chat_bits`) + 3.2-$\sigma$ 4-bit BLAS `sgemm` head. | 
| **Gen 5** | Push 1M to `0.995+` | 1M: **`0.9950` R@10, `1.424 ms`** (`296.8x`) | 1M: **`0.9920` R@10, `2.086 ms`** (`70.6 MB`) | Logarithmic probe scaling + 3-scale Kadanoff RG + serialized 1M benchmarking (`flock`). | 
| **Gen 6** | Modular OOP + User Mechanisms | 1M: **`0.9980` R@10, `1.346 ms`** (`254.6x`); standalone **`1.0000` R@10** (`1.853 ms`) | 1M: **`0.9980` R@10, `2.307 ms`** (`70.6 MB`, `10%F = 1.0000`) | Lock-free deferred `np.unique` dedup + `SearchBody`/`IonGate` OOP + Braided Fibre Alloys + Minkowski Cells + Baker Fold. | 

### B. Role Ecology Audit (Why the 10-Agent Split Worked)

* **Tabula Rasa (Agent 3, minimal context)** repeatedly broke groupthink! Because Agent 3 wasn't anchored to the previous generation's framing, it independently invented **`uint64` `leaf_chat_bits` Bloom masks** (Gen 4, giving `1.0000` 10% filtered recall), **`VFTResidualInt4Index`** (`223 B/v`, Gen 3), and **`TabulaSplitInt8`** (`0%` dup, `0.9990` at 1M, Gen 6).

* **Odd Explorer (Agent 2)** had the highest failure rate (Morton-Gray `0.206`, Prime Torus `0.154`, Poincaré7 `40%` hub sink, brute-force Golay `226.8 s`) — **exactly as intended** — and then struck pure gold with **zero-k-means `TropicalMaxPlus` / `TropicalBraidCayleyInt8`** (`34.5–41.0 s` 1M build, `0.9940` R@10) and **`KadanoffBakerE8Index`** (`100 B/v`, `0.9950` R@10 at 1M).

* **Physics Paragons (Agents 4–7)** drove the hard systems-engineering ceiling: Barnes-Hut FMM + lock-free deferred dedup (Agent 4, `1.173 ms` at 1M), Spin-Glass Braided Alloys (Agent 5, `1.0000` at 1M), Huygens/OS-CFAR gating (Agent 6), and Kadanoff-Baker `74.0 B/v` PDX (Agent 7, `0.9960` at 1M in `70.57 MB`).

* **VFT Cohort (Agents 8–10)** solved both **1M `1.0000` R@10** (Agent 8's Minkowski $42+7n$ cells at `1.853 ms`) and **adversarial semantic chunking** (`1.0000` Boundary F1 across all 7 Regimes A–G for Agent 8 and 13/14 subtests for Agent 9).

* **Balanced 50/50 Synthesizers vs. 75/25 & 25/75 Specialists (Parable Gen 3):** In the Parable 8-Vertex program, the **50M/50F Synthesizer (`G3-A9`)** won `#1 Overall` (`G_adj = 92.89`), while the **75M/25F Hardener (`G3-A8`)** won `#1 Speed` (`0.115 ms` mean) and the **25M/75F Visionaries (`G3-A6`, `G3-A10`)** invented the actual new blind-gauntlet laws (`DNA_MISMATCH_REPAIR`, `CHAPERONE_PROTEIN_FOLDING`). **Key lesson:** you need *all three* ratios in the breeding pool — Visionaries discover laws, Hardeners compress latency, Synthesizers fuse them without regressions.

## 2. The "Wow" Unexpected Events (Surprising Discoveries & Emergent Phenomena)

1. **Pure Python/NumPy Crushing C++ SIMD `FAISS IVF-PQ64`, `hnswlib`, and `USearch` on Recall at 250k:**
   In the head-to-head single-core competitor showdown (`250k × 384-d`), our pure-Python/NumPy `Gen6-Hybrid PDX` (`74.0 B/v`, `17.6 MB` hot RAM) hit **`0.9970` R@10** — demolishing C++ SIMD `FAISS IVF1024-PQ64` (`0.4170` R@10 at `79.9 B/v`), `hnswlib f32` (`0.8830` R@10 at `1,684.5 B/v` — **22.7x more RAM**), and `USearch i8` (`0.7650` R@10). Even on the brutal `HARD-ANISO-250k` power-law stress test, `Gen6-Hybrid PDX` (`0.8860`) beat `FAISS-PQ64` (`0.1860`) by **`+0.700` R@10** and beat `USearch` (`0.8100`) while building **6–10x faster** than `hnswlib` (`12.48 s` vs `120.31 s`).

2. **Two Completely Different Mechanisms Independently Hit Perfect `1.0000` R@10 at 1,000,000 Vectors (Zero Missed Neighbors Across 100 Queries):**
   In Generation 6, after Jarrod introduced three fresh theoretical prompts (Braided Fibre Alloys, Kadanoff-Baker Fold, Minkowski $42+7n$ Cells), **both** Agent 5 (`SGBraidedAlloyInt8Gen6`) and Agent 8 (`VFTMinkowskiCellInt8Gen6`) independently achieved **`1.0000 / 1.0000 / 1.0000` R@10** across 250k, 500k, and 1,000,000 vectors — with Agent 8 doing it in **`1.853 ms` p50** scanning just **`0.71%`** of the million vectors!

3. **The "Contiguous Matrix Beats Hierarchical Pruning" Surprise (Gen 5 Discovery):**
   Intuition said a 2-level Macro-Cone should always beat scanning all leaf centroids directly. Generation 5 proved the opposite up to `4,500` leaves: fancy-indexing `leaf_centers[cand_lids]` actually **lost `0.015–0.048` recall AND ran slower** than a single contiguous BLAS `leaf_centers @ q` (`0.14–0.23 ms`) because L2/L3 cache prefetching on a contiguous array crushes irregular index gathers!

4. **The Lock-Free Deferred `np.unique` Latency Collapse (Gen 6 Agent 4):**
   Simply removing per-leaf Python deduplication from the inner loop and deferring a single vectorized `np.unique(all_ids[top_pos])` until right before Stage-3 rerank dropped 1M `Int8` p50 latency all the way down to **`1.173 ms`** (`1.346 ms` inside full `SearchBody`) — a **`254–263x` speedup** over flat search in pure Python!

5. **The `~0.48 ms` Pure-NumPy Hardware Floor Proof (Gen 6 Agent 7):**
   Instead of endlessly tweaking hyperparameters to hit `< 1.8 ms` at 1M for `74.0 B/v` PDX, Agent 7 microbenchmarked the exact 40-byte tail scoring loop and **proved empirically** that scoring 40 bytes across \~4,000 candidates takes `~0.48 ms` in NumPy alone — pinning pure-NumPy 1M `74 B/v` p50 at `2.30–2.32 ms` (`min = 1.863 ms`) and cleanly identifying the exact threshold where a tiny C/Cython SIMD kernel is required.

6. **Real-World Corpus Humbling a `100/100` Synthetic Champion (Parable Gen 3 → `v2.8.0`):**
   `G3-A9` scored `100/100` on Gen-2 and Gen-3 benchmarks and `86.7%` on sealed blind tests — yet the moment it touched real Chat Context transcripts, three hilarious lexical collisions surfaced: `"residential shed construction"` triggered `is_not` (verb *shed*), `"3D Yes/No field"` triggered `is_not` and cancelled `will_be`, and `"merge conflict dialog"` triggered `cant_be`. That single real-corpus test prevented shipping subtle false-cancellation bugs into production.

7. **0-Swap VM Page-Cache Thrashing & `SIGBUS -7` (Gen 4–5 Infrastructure Surprise):**
   Running 10 parallel 1M-vector agents simultaneously on a 7.95 GiB / 0-swap VM caused OS page-cache eviction (`D`-state stalls `> 45 min`) and `SIGBUS -7` on `/tmp` `1.54 GB` `memmap`s. Introducing a single rule in Gen 6 (`flock /tmp/gen6_1m_bench.lock` + `OPENBLAS_NUM_THREADS=1`) eliminated 100% of thrashing and cut benchmark variance dramatically.

## 3. Pruned Dead Ends (Explicit Negative Knowledge Preserved)

* **Space-filling curves & modular tori** (Gen 1 Agent 2): Morton-Gray 1D (`0.206`), Prime-Residue Torus `mod p` (`0.154`).

* **Poincaré hyperbolic midpoint in 64-D** (Gen 2 Agent 2): collapsed into a `40%` hub sink.

* **Unpolished top-down `7^d` trees** (Gen 2–3): lose `-0.065` to `-0.080` R@10 at 100k–500k.

* **Direct Braided score blending** (`braid_weight = 0.04–0.08` added directly to 384-d leaf `rank_scores`, Gen 6): distorted leaf ordering (`0.9760` at 1M); braided looms must stay restricted to consensus rescue.

* **Truncating 64–72 tail dims for Baker bits** (`H=80/88, T=256/224`) or **cascaded `16B -> 24B` partial-tail pruning**: degraded isotropic recall (`-0.004` to `-0.05`).

* **`RG_SPINGLASS_PHYSARUM` in Parable Gen 3**: `+0.00%` net blind gain for `+0.020 ms` overhead.