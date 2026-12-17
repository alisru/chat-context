# 05. Search, Topic Matching & Cross-AI Skills Architecture (v2.2)

This technical guide documents the **v2.2.x Search & Retrieval Engine** (`ctx/search_engine.py`), the **OS-CFAR Related Topic Matcher** (`ctx/topic_matcher.py`), and the **Central Cross-AI Skills Library** (`ctx/skills_library.py`) built from the Pass 1 + Pass 2 Dialectical Discovery Lab.

---

## 1. Why v2.2 Replaced Standard Hybrid RRF

Standard hybrid search (BM25 `OR` + raw dense cosine + static Reciprocal Rank Fusion `k=60`) broke on five real-world personal-archive failure modes:

1. **Sentence-Final Punctuation Blackouts:** Legacy SQLite FTS5 used `tokenize="unicode61 tokenchars '/._-:'"`, which glued periods and colons onto words (`construction.`, `hegemony:`), causing exact queries like `"hegemony construction"` to return zero FTS5 hits.
2. **Anisotropy & Out-of-Corpus Hallucinations:** Pretrained `BAAI/bge-small-en-v1.5` vectors cluster inside a narrow cone, so gibberish or out-of-corpus queries still produced 0.65–0.75 cosine scores instead of abstaining.
3. **Big-Project Self-Masking (6–10 Result Clipping):** In 20–40 chat flagship projects, arbitrary 65-chat shortlist caps, shortlist `max_df_ratio=0.42`, post-centering ABTT `PC1` subtraction, and bottom-55% noise-floor estimators treated a project's own defining terms and semantic axis as "background clutter."
4. **Un-Embedded Chunk Drops & Embedder Failures:** `_filtered_chunk_ids` required `k.emb IS NOT NULL`, dropping newly synced chunks even in Exact mode, while an unloaded ONNX embedder raised an unhandled 500 error that the extension masked as `Search error (server offline)`.
5. **Conversational Noise & Context Contamination:** Injected Whisper `[Prior Context — Chat Context]` headers, DOM-glued contractions (`folderI've` -> `folderi ve`), openers (`oh right`), and cross-project workflow tokens (`2.1`, `research`, `agents`) poisoned both FTS5 and Related rankings.

---

## 2. The v2.2 Production Search Pipeline (`ctx/search_engine.py`)

`ProductionSearchEngine` executes a deterministic, zero-GPU, zero-LLM 7-stage CPU pipeline:

### Stage 1 — Pre-Index & Query Hygiene (`clean_hygiene_text`)
- Strips injected `[Prior Context — Chat Context]...[/Prior Context]` blocks and UI chrome so cross-chat context injections never pollute search or Related matching.
- Splits DOM-glued contractions (`folderI've` -> `folder I have`) without splitting CamelCase identifiers (`FastMCP`), expands English contractions before tokenization so orphan fragments (`ve`, `ll`, `re`) never exist, and soft-damps conversational openers (`oh right`) and cross-project workflow meta-tokens (`2.1`, `research`, `agents`).

### Stage 2 — Dual-Tokenizer FTS5 (`porter unicode61`) + Trigram Typo Rescue + BM25+/SDM
- `ctx/db.py` migrates `chunks_fts`, `canvases_fts`, and `memory_notes_fts` cleanly to `tokenize="porter unicode61 remove_diacritics 1"` (auto-migrating legacy `tokenchars` databases on startup without losing data).
- `expand_fts_text()` indexes cleaned text alongside space-split code sub-parts (`ctx/fusion_search.py` -> `ctx fusion search py`) so both natural prose with trailing punctuation and code paths match reliably.
- Queries run tiered `AND` -> `OR` FTS5 matching scored with **BM25+** (preventing long chats from being crushed) plus **Sequential Dependence Model (SDM)** ordered-bigram and proximity-span bonuses so compound concepts like `"hegemony construction"` beat single-word distractors.
- If a query token yields zero FTS5 hits (e.g. `hegemny constructon`), an in-memory **character-trigram + bounded Levenshtein (<= 2)** rescue maps it to the closest corpus vocabulary token.

### Stage 3 — Offline Corpus-Mined Acronym & Alias Graph (`term_aliases`)
- `extract_acronyms_from_db()` mines parenthetical definitions such as `IRM (Infinitesimal Reality Math)` into SQLite's `term_aliases` table.
- At query time (< 0.5 ms), coined personal acronyms unknown to pretrained embeddings are automatically expanded before both lexical and dense scoring.

### Stage 4 — Mean-Only ABTT (`pc_weight=0.0`) + `int8` Oversampling Funnel
- **Critical Discovery (ABTT `PC1` Trap):** Removing `PC1` on a personal archive erases the user's largest project cluster (collapsing signal-to-noise by >4x). Chat Context v2.2 strictly uses **Mean-Only ABTT** (subtracting the global corpus mean vector `abtt_mean` and re-normalizing, with `pc_weight = 0.0`).
- Vectors are quantized to `int8` for fast Stage-1 oversampling, then rescored exactly in float32. Un-embedded chunks (`emb IS NULL`) pass straight through via lexical scoring in both `exact` and `hybrid` modes.

### Stage 5 — Deterministic 4-Lane Intent Router + Smooth QPP Dynamic Alpha
- `classify_intent_lane(query)` routes each query in < 0.1 ms into one of four lanes: `NAVIGATIONAL_TITLE`, `EXACT_CODE`, `TEMPORAL`, or `CONCEPTUAL`.
- Post-retrieval **Query Performance Prediction (QPP)** (`NQC`, `WIG`, peak SNR with smooth `log1p` scaling) dynamically sets the lexical/dense fusion weight `alpha_lex` per query—shifting toward lexical on code/exact/acronym lookups and toward dense on conceptual zero-lexical queries.

### Stage 6 — Intent-Gated ACT-R Power-Law Recency
- Recency decay (ACT-R power-law activation) activates **only** when the query carries explicit temporal cues (`latest`, `recent`, month/year markers), preventing recency bias from burying foundational evergreen notes.

### Stage 7 — Guard-Band OS-CFAR Dynamic Sizing + Coverage-Guarded GeneralQPP Abstention
- **Radar OS-CFAR (`guard_band = 45`):** Isolates the top `G` candidates as a guard band and estimates the clutter noise floor strictly from non-guard background ranks, preventing 20–40+ chat flagship projects from masking themselves.
- **Coverage-Guarded GeneralQPP Abstention:** Evaluates pure-ABTT cosine peak/SNR alongside primary lexical token coverage to cleanly abstain (0 results) on gibberish and single-word homonym out-of-corpus queries.
- **Graceful Lexical Degradation:** If `embed_query()` fails or the embedding matrix is empty, `/api/search` returns HTTP `200` with lexical-only hits and `"degraded": "lexical_only"` instead of HTTP `500` or `[]`.

---

## 3. Verified Benchmark Scorecard

Evaluated on the 16-query Favorable + Adversarial benchmark suite (`PYTHONHASHSEED=20261210`, 181 chats / 390 chunks; theoretical Composite ceiling = `0.9839` because 28-chat `BigProj R@25 <= 25/28 = 0.8929`):

| Engine | Fav NDCG | Adv NDCG | BigProj R@25 | Trap Acc | Abstain | Mean / P95 (ms) | Composite |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `Baseline v2.1` | 0.7587 | 0.9622 | 0.3571 | 0.75 | 0.00 | 0.29 / 0.64 | **0.6338** |
| **`v2.2 Production Ideal`** | **0.9930** | **0.9952** | **0.8929** | **1.00** | **1.00** | **1.34 / 2.06** | **0.9810** |

- **5,000-Chunk / 1,250-Chat CPU Scale Test:** Mean `11.41 ms` | P50 `11.93 ms` | P95 `19.88 ms` | Max `20.90 ms`.
- **Related Topic Matcher (`ctx/topic_matcher.py` v2.2):** Score-ranked 180-candidate shortlist + global corpus DF + Mean-Only ABTT + Guard-Band OS-CFAR recovers **29/29** chats in a 30-chat flagship project with `0` false positives while keeping singleton chats at `[]`.

---

## 4. Central Cross-AI Skills Library (`ctx/skills_library.py`)

Chat Context v2.2.1+ acts as a local **Cross-AI Skills Hub** stored in `skills/<slug>/SKILL.md` (and optionally discovering skills from `~/.claude/skills`, `~/.gemini/antigravity/skills`, and `~/.cursor/skills`):

- **`list_skills(query, include_local_agents)`**: Lists all available reusable skills with descriptions and bundled resource file lists.
- **`get_skill(name, include_resources)`**: Returns the exact verbatim `SKILL.md` (with YAML frontmatter) plus optional bundled scripts/references and an `install_hint` so any connected AI (Gemini, Claude, Cursor, Antigravity) can install the skill via its native skill saver without manual copy-pasting.
- **`save_skill_to_library(name, content, resources, overwrite)`**: Lets any AI push a new or updated skill into the shared library.
- **`sync_skills_to_local_agents(targets, skill_names)`**: Mirrors skills directly into local coding agent folders (`claude`, `antigravity`, `cursor`, or custom paths).
- **MCP Resources & REST API:** Exposes `skill://<slug>` via MCP `resources/list` and `resources/read`, plus `GET /api/skills`, `GET /api/skills/{name}`, and `POST /api/skills`.

## 4. NotebookLM Topic Tags & Missing-Source Suggester (`ctx/notebook_suggester.py`)

- **Topic Tag Extraction (`extract_notebook_tags`):** Mines ranked phrases (bigrams) and high-specificity unigrams from the notebook title, captured `notebook_sources`, `notebook_studio_items`, and opening messages while filtering NotebookLM noise tokens and file extensions.
- **Gap Discovery (`suggest_notebook_sources`):** Excludes already-matched `matched_chat_id`s, `matched_canvas_id`s, and high-overlap existing source titles (`Jaccard >= 0.72`), then ranks missing local Canvases and related Chats by tag overlap + `find_related_chats_sqlite` similarity.
- **Surfaces:** Exposed via `GET /api/notebook/{cid}/suggestions`, MCP tool `suggest_notebook_sources` (full + compact `explore` group), and the Web Dashboard's NotebookLM **🏷️ Topics** bar + **✨ Suggested Sources** tab.

## 5. Production Timeout & Concurrency Hardening (v2.2.2)

- **Zero Write Locks on GET `/api/search`:** Replaced `id(con)` cache keys with SQLite file-path keys under `threading.Lock`, made `_get_acronyms` strictly read-only on live search (moving chunk acronym mining to `_worker`), and precomputed Mean-Only ABTT `int8` vectors once per `rev` in `_get_chunk_index`.
- **Bounded ONNX Embedding (`1.8s` / `1.5s`):** Query embedding runs in a non-blocking executor so cold-loading or worker-contended ONNX degrades cleanly to `lexical_only` instead of stalling past the extension's 12s timeout.
- **Vectorized Topic Matcher (`10.96s -> 1.29s`):** Eliminated 336k per-term set allocations in `_compute_clonal_anergy()`, added `@lru_cache` on `_term_specificity_weight()`, vectorized `BM25FIndex.sym_matrix()` (`Q @ S.T`), inverted `ThresholdedBipartiteGraph` to `O(nnz)` `float32` capped at 2,500 entities, and computed exact query-row Chamfer + BLAS centroid CSLS.
- **Extension Resilience (`background.js`):** Parallel port probing (~1.2s worst case vs. 12s serial) and `350ms` `chrome.storage` timeouts against full-disk LevelDB stalls.

## 6. PARAGON-HQI Upgrades & Short-Token Hardening (v2.2.3–v2.2.6)

- **Tier-0 Phrase & `NEAR(..., 8)` Rescue + Contraction/Numeric Hygiene (v2.2.3):** Preserves hyphenated numeric tokens (`3-4`), normalizes apostrophe-less contractions (`dont`, `cant`, `wont`), raises per-chat chunk shortlist cap to `8`, and adds hit-centered snippets (`_centered_snippet()`).
- **Short-Token FTS5 Guard (v2.2.4):** Skips expensive Tier-2 `OR` + `ORDER BY bm25` posting scans when Tier-0/Tier-1 already return `>= 40` candidates, excludes 2-char tokens from fallback `OR` scans when longer tokens exist, and enforces word-boundary regex for short (`<= 3` char) title matches.
- **PARAGON-HQI Stage-2 & Abstention Layer (v2.2.6):**
  - *Dual-Tier Acoustic-Phonetic Typo Rescue:* `phonetic_norm` + `consonant_skeleton` + `damerau_levenshtein` alongside trigram matching.
  - *Exact $O(K)$ $\chi^{(2)}$ Sum-Frequency Intermodulation:* Vectorized nonlinear multi-concept conjunction scoring prevents single-term distractors from outranking multi-concept hits.
  - *Complementary-Bitmask Adjacent-Turn Bridge:* Boosts `idx ± 1` turns in the same chat only when `(nb_mask & ~c_mask) != 0`.
  - *Anti-Burstiness Sublinear BM25:* Dampens repetitive single-term burst chunks (`burst_ratio > 0.22`).
  - *Zero-Norm Safe ABTT + EVT-MDL Shannon-Bit Barrier + 1D Otsu Cliff:* Prevents `-mu` ghost vectors on zero-norm queries, applies $I_{\text{bits}} = z^2 / (2 \ln 2)$ abstention on zero-lexical dense queries, and combines OS-CFAR with plateau-guarded 1D Otsu cliff detection.
---

## v2.3.0 Search Engine Extensions

v2.3.0 extends the v2.2.6 PARAGON-HQI pipeline without breaking any existing contracts:
- `ProductionSearchEngine.search(...)` now accepts optional `pdx_index` (`IncrementalPDXIndex`, `PDX-LM4`) and 4-tuple `(ids, mat_i8, scales_f32, abtt_mean)` per-vector symmetric `int8` chunk indexes, preserving all QPP, EVT-MDL, Otsu, and OS-CFAR gates.
- `FourArmFusionEngine` routes `_arm_dense()` through `pdx_index` when loaded, decodes all five embedding codecs (`388B`/`386B`/`1536B`/`768B`/`384B`), and supports `omega_tier`-aware recency decay in `_arm_temporal()`.
- `topic_matcher.py` decodes all five embedding codecs and applies a `+1.6` Stage-1 shortlist boost for 1-hop `PCEC-Givens` `shortcut` edges.

See [**06. Storage & Geometry Architecture (v2.3)**](06_STORAGE_AND_GEOMETRY_ARCHITECTURE_V2.3.md) for the complete v2.3.0 specification.
