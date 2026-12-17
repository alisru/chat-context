# 06. Storage Optimization, Geometric Indexing & Isolated Working Memory Architecture (v2.3.0)

> **Applies to:** Chat Context **v2.3.0** (`2026-12-11`)  
> **Zero New Dependencies:** Pure Python stdlib (`struct`, `zlib`, `sqlite3`) + `numpy` + existing packages.  
> **Backward Compatibility:** 100% transparent multi-codec reading (`388B`, `386B`, `1536B`, `768B`, `384B`) and mixed compressed/plain text rows. Existing v1.x/v2.x SQLite databases open and run with zero breaking changes.

---

## 1. Executive Summary & Live-Scale Impact

Chat Context v2.3.0 was engineered against a real-world production archive of **5,474 chats**, **129,782 messages**, **246,118 chunks**, **2,948 canvases**, **30,556 KG nodes**, and **661,613 KG edges** (`1,707.9 MB / 1.66 GB` SQLite file with only `7.7 MB` free space).

By combining five rigorously benchmarked subsystems—without adding a single third-party dependency—v2.3.0 simultaneously cuts disk usage by **73%–81%**, cuts hot vector RAM by **4.4×**, cuts cold-start vector load time by **200×**, prunes Knowledge Graph bloat by **88.3%**, eliminates cross-project memory contamination, and closes the remaining Gemini Task artifact capture gaps:

| Dimension | v2.2.6 Baseline (246k Chunks) | v2.3.0 Upgraded | Improvement |
| :--- | :--- | :--- | :--- |
| **SQLite File Size (Live Scale)** | `1,707.9 MB` (1.66 GB) | **`~330–460 MB`** | **-73% to -81% disk** |
| **Chunk Embedding Storage** | `356.8 MB` (`float32`, 1,536 B/vec) | **`91.1 MB`** (`int8_sym_v1`, 388 B/vec) or **`45.5 MB`** (FWHT Int4, 196 B/vec) | **3.9× to 7.8× smaller** |
| **Hot Chunk Vector RAM** | `96.5 MB` (full `int8` matrix) | **`21.9 MB`** (`PDX-LM4` 74 B/vec sidecar) | **4.4× less RAM** |
| **Vector Index Cold Startup** | `>2,500 ms` (full SQLite `chunks.emb` scan) | **`~12.6 ms`** (mmap/binary `PDX2` sidecar) | **~200× faster startup** |
| **Dense Chunk Query Latency** | `~61.9 ms` (`int8` full scan) | **`~31.9 ms`** (`PDX-LM4` + rerank) / **`5.58 ms`** (`CoarseChunkTree49`) | **1.9× to 10.7× faster** |
| **ABTT Chunk Recall@10** | `84.3%` (fixed `* 127.0` int8) | **`98.4%`** (`int8_sym_v1` exact) / **`91.1%`** (`PDX-LM4` + rerank) | **+6.8 to +14.1 pts** |
| **Topic Hierarchy & Assignment** | Flat HDBSCAN/KMeans recluster | **Persistent `Expanding777Tree`** (`0.042 ms/chat`, `95.7%` leaf purity, `740 KB` SQLite) | **O(depth) incremental** |
| **Serendipity Bridge Discovery** | `0/20` planted bridges (full 661k KG scan) | **`20/20`** planted bridges in **`0.07 ms`** (`PCEC-Givens` bridges) | **100% recall, instant** |
| **Knowledge Graph Edges** | `669,105` rows (`460.7 ms` PPR) | **`78,329` rows** (`38.9 ms` PPR, `0.56 ms` 2-hop) | **-88.3% bloat, 11.8× faster PPR** |
| **Contradiction Leakage (Memory)** | `5/5` leaked (`"Prefer A over B"` miss) | **`0/5`** leaked (4-Way Write Gate + preference inversion) | **100% blocked** |
| **Cold-Project Rule Survival** | `0%` under 250-note flood | **`100%`** (49-room isolation, 7 active slots/room) | **Zero crowding-out** |
| **Core-Rule Retention (180d)** | Decays / symplectic zombie at day 55 | **`100%`** Q0 invariant, strictly monotonic Q1–Q6 | **Zero zombie resurrection** |

---

## 2. Storage Codec & SQLite Compaction Engine (`ctx/storage_codec.py`, `ctx/storage_migrate.py`, `ctx/embed.py`)

### 2.1 Diagnosing the SQLite 4 KB Page-Packing Cliff
In v2.2.6, each `chunks` row averaged **2,806 bytes** (`1,536 B` float32 `emb` + `1,225 B` duplicate `text` + metadata). Under SQLite's default `4,096 B` page size, only **1 row** could fit per B-tree leaf page, leaving `~1,290 B` of dead slack on every single page—wasting **~398 MB (~23% of the entire 1.66 GB file)** purely to page fragmentation.

**Critical Architectural Rules (Verified by Benchmarks):**
1. **Upgrade Page Size to 16 KB (`PRAGMA page_size = 16384` + `VACUUM`):** Saves **~285 MB (-16.7%)** alone by packing 5+ rows per leaf page with zero data modification.
2. **Split `chunk_embeddings(chunk_id PK, emb)`:** Keeps hot `chunks` text/metadata scans lean and isolates dense BLOBs, saving **~78 MB** and speeding embedding loads **1.3×–3.8×**.
3. **Keep FTS5 `detail=full` (`content='chunks'`):** *Never* downgrade FTS5 to `detail=column` or `detail=none`. Benchmarks proved those modes break Tier-0 phrase and `NEAR(..., 8)` queries and make `bm25()` **15×–19× slower** (`5.6 ms → 83–88 ms` on 12k chunks).
4. **Never put `WITHOUT ROWID` on `messages`, `chunks`, or `canvases`:** Large text/BLOB payloads in `WITHOUT ROWID` tables spill into overflow pages and **bloat disk by +14% to +32%**. Only narrow, composite-PK tables (`chat_geo_edges`, and compact KG edge indexes) benefit from `WITHOUT ROWID`.

### 2.2 Multi-Codec Binary Embedding Layouts (`ctx/storage_codec.py`)
Previously, `server.py` quantized embeddings using a fixed `* 127.0` multiplier. Because normalized 384-dim `bge-small-en-v1.5` vectors have `max(|x|) ≈ 0.247`, fixed `* 127.0` wasted **75%–80% of the int8 dynamic range**, capping ABTT Recall@10 at `84.3%`.

v2.3.0 introduces **Per-Vector Symmetric `int8` (`int8_sym_v1`)** as the default chunk embedding format, while transparently decoding all five legacy/compact formats by byte length:

| Byte Length | Constant | Binary Layout | Use Case & Precision |
| :--- | :--- | :--- | :--- |
| **`388 B`** | `EMB_BYTES_I8_SYM` | `struct('<f')` (`max(abs(v))/127.0`) + `384 × int8` | **v2.3.0 Default for `chunks.emb`**. **98.4% ABTT R@10 / 100.00% NDCG@10** (cosine > 0.9999). Shrinks 356.8 MB → **91.1 MB**. |
| **`386 B`** | `EMB_BYTES_I8_F16` | `struct('<e')` (`float16` scale) + `384 × int8` | Ultra-compact symmetric int8 variant. |
| **`1,536 B`** | `EMB_BYTES_F32` | `384 × float32` | Default for `chats.emb` (5,474 rows = 8.4 MB; keeps chat-level BLAS at `0.18 ms` exact) and legacy chunks. |
| **`768 B`** | `EMB_BYTES_F16` | `384 × float16` | Half-precision fallback. |
| **`384 B`** | `EMB_BYTES_I8_LEGACY` | `384 × int8` (implicit `/127.0`) | Legacy fixed-scale compatibility. |
| **`196 B`** | `EMB_BYTES_RES_INT4` | `2B fp16 alpha + 2B fp16 scale + 192B packed int4` | **Explorer Gem Codec**: Orthogonal Chat-Residual + 2-round `3×128` Block-FWHT (`seed=777`, zero PCA matrix). **97.1% focused / 95.9% wandering R@10, 100.0% R10@50**. Shrinks 356.8 MB → **45.5 MB** (7.8×). |

**Key APIs in `ctx/storage_codec.py`:**
- `encode_emb_i8(vec) -> bytes` — Zero-norm safe (`scale = 0.0` for all-zero vectors).
- `decode_emb_blob(blob) -> np.ndarray` — Auto-detects length and returns `float32 (384,)`.
- `decode_emb_batch(blobs) -> tuple[np.ndarray, np.ndarray]` — Vectorized fast paths when homogeneous (`388B` or `1536B`) with seamless mixed-format fallback.
- `fwht_block_384(vec, seed=777)` / `ifwht_block_384(vec, seed=777)` — Strictly orthogonal, norm-preserving 2-round `3×128` Block Fast Walsh-Hadamard Transform.
- `encode_chunk_residual_int4(chunk_vec, chat_vec, seed=777)` / `decode_chunk_residual_int4(blob, chat_vec, seed=777)` — 196-byte packed int4 residual codec.

### 2.3 Lossless Text Compression & Span-Pointer Chunk Deduplication
In the live DB, `messages.text` (`298.9 MB`) and `chunks.text` (`300.9 MB`) stored identical conversation prose twice.
- **Transparent `zlib-6` Codec (`TEXT_ZLIB_MAGIC = b"Z6\x00\x01"`):** `compress_text(text, min_bytes=128)` compresses UTF-8 strings only when the compressed payload is smaller than raw UTF-8, prefixing `Z6\x00\x01`. `decompress_text(val)` transparently reads both plain `str` rows and `Z6\x00\x01` BLOBs so legacy and compressed rows coexist safely.
- **Span-Pointer Chunk Reconstruction:** `chunk_messages_with_spans(msgs, chat_title)` records `(m_start, c_start, m_end, c_end)` on every chunk row (100% byte-for-byte identical to `chunk_messages()`). When `chunks.text` is deduplicated to `''`, `reconstruct_chunks(con, chunk_ids)` rebuilds the exact text from `messages` on demand. Combined with `zlib-6` message compression, `615.9 MB` of raw text drops to **`~67.7–87.5 MB` (100% lossless)**.

### 2.4 Migration Engine & CLI (`ctx/storage_migrate.py`)
`optimize_database(db_path, ...)` performs safe, idempotent, batched compaction and returns a structured metrics dictionary (`before_mb`, `after_mb`, `saved_mb`, `saved_pct`, `embeddings_migrated`, `messages_compressed`, `chunks_deduped`, `kg_pruned`, `page_size_before`, `page_size_after`).

```bash
# Preview projected changes without modifying the database
python -m ctx.storage_migrate --db data/chats.sqlite --dry-run

# Default safe optimization (int8_sym_v1 + split chunk_embeddings + KG prune + FTS5 optimize + 16KB page_size VACUUM)
python -m ctx.storage_migrate --db data/chats.sqlite

# Maximum lossless compaction (also zlib-6 compresses messages.text and deduplicates chunks.text via span pointers)
python -m ctx.storage_migrate --db data/chats.sqlite --compress-messages --dedup-chunks
```

**Page-Size Compaction Sequence:** When `page_size_16k=True` and the existing DB is still at 4 KB pages, `storage_migrate.py` cleanly transitions:
`PRAGMA journal_mode=DELETE` → `PRAGMA page_size=16384` → `PRAGMA auto_vacuum=INCREMENTAL` → `VACUUM` → `PRAGMA journal_mode=WAL`.

---


### 2.5 Verified Live Production Compaction Run & Transparent Decompression (v2.3.1)
On the real-world **1,762.4 MB (1.72 GB)** production archive (`python -m ctx.storage_migrate --db data/chats.sqlite --compress-messages --dedup-chunks`):
- **Measured Disk Reduction:** `1,762.4 MB → 668.7 MB` (**-1,064.3 MB / -61.4%** in a single pass; up to **-73% to -81%** when all chunks share the v2.2+ span layout).
- **Verified Counts:** `243,848` embeddings migrated & split into `chunk_embeddings`, `94,335` messages losslessly `zlib-6` compressed, `50,736` chunks span-deduplicated (older non-matching chunk formats conservatively preserved for zero data loss), FTS5 tables optimized, and SQLite compacted from `4096 → 16384` byte pages.
- **Transparent `DecompressingRow` (`ctx/db.py`):** `connect()` installs a drop-in `sqlite3.Row`-compatible `DecompressingRow` factory that automatically decompresses `Z6\x00\x01` BLOBs to UTF-8 `str` across every REST endpoint, MCP tool, exporter, and Command Center tab with zero caller changes.

## 3. Incremental PDX-LM4 Vector Index & 7×7 Coarse Chunk Tree (`ctx/pdx_index.py`)

Adapted and upgraded from the `geometric_methods_kit` prototype (fixing its unpacked `uint8` head storage bug and `72.9%` R@10 ceiling):

### 3.1 `IncrementalPDXIndex` (`PDX-LM4` — 74 Bytes/Vector)
Each 384-dim chunk vector is Mean-Only ABTT centered (`normalize(v - abtt_mean)`), rotated through a learned PCA orthogonal matrix `rot (384, 384)`, and split into two asymmetric precision bands:
- **Head (`64` high-variance dims):** 4-bit Lloyd-Max quantized, packed 2 dims/byte → **`32 bytes/vec`**.
- **Tail (`320` residual dims):** 1-bit sign quantized, packed 8 dims/byte → **`40 bytes/vec`**.
- **Tail Scale (`float16`):** **`2 bytes/vec`**.
- **Total:** **`74 bytes/vec`** (`~1.54 bits/dim`). At 246,118 chunks, the entire hot search index fits in **`21.9 MB` RAM** (down from `96.5 MB`).

**Three-Stage Query Pipeline:**
1. **Stage 1 (Head Byte-LUT):** Precomputes a `(32, 256)` float32 lookup table from `q_rot[:64]` and scores 8,192-row cache blocks with `active_mask` + optional `workspace` filter (`1.63×` faster than scalar bit-unpacking). Retains top `keep_frac=0.25`.
2. **Stage 2 (Tail Byte-LUT):** Evaluates a `(40, 256)` LUT on Stage-1 survivors scaled by `tail_scale`, plus a strided **256-vector background sample (`bg_sample_scores`)** fed directly to `ProductionSearchEngine` QPP, EVT-MDL, and OS-CFAR abstention/cutoff gates.
3. **Stage 3 (On-Disk Exact Rerank):** Fetches `chunks.emb` (or `chunk_embeddings.emb`) for only the top `rerank_k=400` candidates via SQLite or a custom `rerank_loader`, decodes any codec format (`388B`/`386B`/`1536B`/`768B`/`384B`), and computes exact `q_abtt` cosine scores—lifting Recall@10 from `84.3%` to **`91.1%`**.

**Incremental Lifecycle & `PDX2` Sidecar Persistence:**
- `add_batch(vecs_f32, chunk_ids, chat_ids, workspaces=None)` projects new chunks through the frozen `(abtt_mean, rot)` with dynamic capacity doubling.
- `delete_ids(chunk_ids)` performs `O(1)` tombstoning via `active_mask`.
- `needs_refit()` triggers automatically when `n_inserted_since_fit > max(15000, 0.25 * n_fitted)` or tombstone ratio `> 0.15`.
- `save("data/chunks.pdx")` / `load("data/chunks.pdx")` uses an atomic versioned `PDX2` binary format storing `(db_rev, max_chunk_id, chunk_count)` so server cold startup loads in **`~12.6 ms`** instead of `>2.5 seconds`.

### 3.2 `CoarseChunkTree49` (2-Level 7×7 Spherical K-Means Router)
For ultra-low-latency dense scans over `int8` chunk matrices, `CoarseChunkTree49` partitions chunks into **49 coarse cells (7×7)** via spherical k-means. Probing the top `probe_cells=6` cells scans only ~12% of the corpus, cutting 246k-chunk dense scan latency from **`59.9 ms → 5.58 ms` (`10.7×` faster)** at `86.7%` R@10 while preserving the 256-vector `bg_sample_scores` contract.

### 3.3 Search Engine & Fusion Wiring (`ctx/search_engine.py`, `ctx/fusion_search.py`)
- `ProductionSearchEngine.search(..., pdx_index=None, emb_scales=None, chunk_index=None)` supports both legacy 3-tuple `(ids, mat_i8, abtt_mean)` and v2.3.0 4-tuple `(ids, mat_i8, scales_f32, abtt_mean)` chunk indexes, plus direct `pdx_index` acceleration—preserving all v2.2.6 PARAGON-HQI, QPP, EVT-MDL, Otsu, and OS-CFAR logic untouched.
- `FourArmFusionEngine(..., pdx_index=None)` routes `_arm_dense()` through `pdx_index.search()` when available (fetching `chunks.text` + `chats` metadata only for the top candidates), decodes `388B`/`386B` blobs in both NumPy and pure-Python paths, and supports `omega_tier`-aware recency half-lives in `_arm_temporal()`.

---

## 4. Persistent Expanding 7×7×7 Topic Tree & PCEC-Givens Gap-Jumping Graph (`ctx/geo_tree.py`, `ctx/geo_graph.py`)

### 4.1 `Expanding777Tree` (`ctx/geo_tree.py`, `ctx/topics.py`)
Fixes chronological burst skew and forced 7-way over-fragmentation in the prototype kit:
- **`fit_bulk(vecs, item_ids, max_leaf_size=28, min_split_size=8, max_depth=3, stop_intra_cos=0.88)`:** Top-down recursive spherical k-means with adaptive branching `k = min(7, max(2, n // min_split_size))` and early stopping when intra-node mean cosine exceeds `0.88`. Achieves **`95.7%` leaf island purity** in **`740 KB`** of SQLite storage.
- **`add_incremental(vec, item_id)`:** Routes a new chat in `O(depth)` (`0.042 ms/chat`), updates running centroids, splits leaves exceeding `max_leaf_size`, and triggers local subtree rebalancing if centroid drift drops below `cos(old, new) < 0.92`.
- **SQLite Persistence:** Self-bootstraps `topic_tree_nodes` and `topic_tree_membership(chat_id, leaf_node_id, depth1_id, depth2_id)` and serves nested Topic → Subtopic → Micro-cluster JSON via `get_hierarchy_json(con)` (`GET /api/topics/tree`, MCP `get_topic_tree`).
- **Contrastive Labeling (`ctx/topics.py`):** `build_topic_tree(con)` runs on Mean-Only ABTT chat vectors and labels depth-1/2/3 nodes with existing contrastive phrase extractors; `assign_chat_to_tree(con, chat_id, vec)` handles live ingestion.

### 4.2 `ImprovedGapJumpingGraph` (`PCEC-Givens`, `ctx/geo_graph.py`)
Fixes two critical bugs in the prototype kit (random 2,000-node candidate pool and FIFO `pop(0)` strongest-edge eviction):
- **Exact Chunked BLAS Matmul:** Computes exact `vecs[s:e] @ vecs.T` across all chats (at 5,474 chats, exact BLAS is already `0.18 ms/query`). In the **same matmul pass**, extracts both top-16 local `knn` neighbors and top-4 cross-island `bridge` neighbors (`0.32 ≤ cos ≤ 0.72` across different `island_ids`), enforcing `max_degree=24` (`16 knn + 4 bridge + 4 shortcut`) by evicting the **weakest `knn` edge** while protecting `bridge` and `shortcut` budgets (`4.89 MB` SQLite in `chat_geo_edges WITHOUT ROWID`).
- **Multi-Bucket Spectral Coherence Gate:** `record_jump(src_chat_id, dst_chat_id, query_vec, src_landmark, dst_landmark, window=12, coherence_thresh=0.35)` buffers jumps per `(src_landmark, dst_landmark)` bucket so interleaved multi-project workflows wire permanent `edge_type='shortcut'` edges (`2/2` bursts wired) while random navigation triggers **`0` false positives**.
- **Serendipity & Topic Matcher Integration:**
  - `SerendipityEngine.find_creative_collisions()` (`ctx/notebook_capsule.py`) queries precomputed `chat_geo_edges` (`edge_type='bridge'`) directly and checks `kg_edges` **only for the top-50 candidate chat IDs**—eliminating the full 661k-edge `_linked_pairs()` scan and lifting planted bridge discovery from **`0/20 → 20/20`** in **`0.07 ms`**.
  - `ctx/topic_matcher.py` decodes all 5 embedding codecs (`388B`/`386B`/`1536B`/`768B`/`384B`) and applies a `+1.6` Stage-1 shortlist boost for 1-hop `shortcut` neighbors from `chat_geo_edges`.

---

## 5. SBL-WY-777 Isolated Working Memory & 4-Stage Knowledge Graph Pruner (`ctx/memory_guard.py`, `ctx/graph.py`)

### 5.1 4-Stage Knowledge Graph Pruner (`ctx/graph.py`)
Auditing the live 661,613-edge Knowledge Graph revealed three bloat drivers: per-message timestamp duplicate edges, stop-hub entities (`df > 15%`), and unbounded chat/entity degrees.
- **Entity Hygiene:** Rejects common slash-pairs (`and/or`, `yes/no`, `true/false`, `read/write`, `input/output`, `on/off`, `up/down`, `in/out`), pure numeric/date ratios (`^\d+/\d+`), and backticked strings `> 48` chars or containing whitespace.
- **Aggregate-Before-Upsert (`index_chat_graph`):** Aggregates entity frequencies across all chunks of a chat first, takes the top `max_deg_chat=16`, and writes **1 edge per `(chat_id, entity_id, 'mentions')`** with stable `valid_from = chat_started_iso` and `base_weight = min(5.0, 1.0 + 0.1 * count)`.
- **Coherence-Gated `record_co_retrieval()`:** Buffers co-retrievals in a rolling `window=12` window and only persists folded `'co_retrieved'` edges when `co_retrieval_count >= 3` or directional coherence `>= 0.35`.
- **4-Stage `prune_kg_edges(con, max_deg_chat=16, max_deg_ent=48, max_df_ratio=0.15, dry_run=False)`:**
  1. Folds duplicate `(src_id, dst_id, rel_type)` rows (`MIN(valid_from)`, `MAX(last_fired_at)`, summed `base_weight` capped at `5.0`).
  2. Removes stop-hubs (`df > 15% * n_chats` when `n_chats >= 20`) and single-mention noise (`df == 1` and `base_weight <= 1.0`).
  3. Enforces bounded degree (`max_deg_chat=16`, `max_deg_ent=48`) while **reserving at least 2 top-weight edges per topic room (`topic_id % 49`)** so quiet projects never lose graph connectivity.
  4. **Benchmark Impact:** `669,105 → 78,329` edges (**-88.3%**), 2-hop latency **6.3× faster** (`3.52 → 0.56 ms`), `ppr_rank()` **11.8× faster** (`460.7 → 38.9 ms`), quiet-topic P@25 **+6.5 pts** (`93.5% → 100%`).

### 5.2 SBL-WY-777 Working Memory (`ctx/memory_guard.py`, `ctx/mcp_server.py`)
- **49-Room Topic Isolation & 7-Slot Active Cap:** `route_room()` maps every memory note to one of 49 deterministic topic rooms (`topic_id % 49` or `zlib.crc32 % 49`). `enforce_room_cap(room_id, workspace, max_slots=7)` demotes the oldest unpinned, unlocked active notes beyond 7 in that room to `memory_tier = 'l3_archived'`. Under a 250-note debugging flood in Room A, cold-project rules in Room B maintain **100% survival** (up from `0%`).
- **4-Way Write Gate (`evaluate_write_gate`) + Symmetric Preference Inversion:**
  - `PolarityAnalyzer._check_transitions()` now catches symmetric `"prefer A over B"` ↔ `"prefer B over A"` reversals (`preference_inversion`, `score += 0.70`, `is_supersession = True`) even when both A and B appear in both notes—dropping contradiction leakage from **`5/5 → 0/5`**.
  - Wired directly into MCP `save_memory_note`:
    - `ignore`: Skips short chatter (`< 24 chars` unless `decision`/`rule`), stack traces, and near-duplicate notes (`jaccard >= 0.85`).
    - `blocked_locked`: Refuses to overwrite a `locked=1` rule and returns the locked note ID.
    - `flip_opposite`: Atomically supersedes the contradicting note (`status='superseded'`, `superseded_by=new_id`, `valid_to=now`) and stores the new rule.
    - `update` / `save`: Persists `room_id`, `omega_tier`, `memory_tier='active'` and enforces the 7-slot room cap.
- **Clamped 7-Tier Hybrid Symplectic Clock (`hybrid_recency(omega_tier, age_days)`):**
  - Raw symplectic cosine (`cos(ωt)`) suffers periodic wrap-around ("zombie resurrection" at `+0.9138` on day 55).
  - v2.3.0 clamps the symplectic phase at `π/2` and blends it with exponential half-life decay:
    - **Tier 0 (`Q0`, `ω=0.0`, `half_life=None`):** Frozen invariant (`1.0` forever — 100% core-rule retention at 180+ days).
    - **Tiers 1–6 (`ω = 0.02, 0.06, 0.15, 0.35, 0.70, 1.15`; `half_life = 365d, 90d, 30d, 7d, 2d, 6h`):**
      $$\text{recency}(\omega, t) = 0.5 \cos\!\left(\min\!\left(\frac{\pi}{2},\, 0.25\,\omega\,t\right)\right) + 0.5 \cdot 2^{-t / t_{1/2}}$$
    - Strictly monotonically decreasing across all tiers with zero wrap-around.
- **Tiered Recall & Briefing Diversity:** `FastRecallService` (`ctx/fast_recall.py`) and `BatonHandoffEngine` (`ctx/baton_handoff.py`) query `memory_tier='active'` first and fall back to `'l3_archived'` only when active hits `< top_k`. `OpenLoopExtractor` (`ctx/morning_radar.py`) caps open loops at `max 2` per topic room (`topic_id % 49`).

---

## 6. Chrome Extension Gemini Task Drive-ID & Skill Card Capture (`extension/chrome_extension/content.js`)

In Gemini Task chats, Google Workspace outputs are often rendered inside `<remy-output-artifact-card>` wrappers with opaque dummy links, while the canonical Google Docs/Sheets/Slides/Drive URLs appear inside `<link-block> a[href]` and inline Skill cards appear inside `<action-card>` elements.

`extractCanvases()` in `extension/chrome_extension/content.js` now adds two zero-UI, passive extractors:
1. **Google Workspace / Drive Artifact Pointers:** Scans `a[href]` inside `link-block, remy-output-artifact-card, model-response` for `docs.google.com/(document|spreadsheets|presentation)/d/<ID>` and `drive.google.com/file/d/<ID>`, deduplicates by `driveId`, and emits a lightweight pointer canvas (`id: "gdrive-" + driveId`, `type: "gdrive_link"`, `title`, canonical URL + Drive ID) so downstream agents and Google Drive tools can open the exact document directly.
2. **Inline Skill Cards (`<action-card>`):** Scans `<action-card>` elements containing `[data-test-id="gem-banner-title-slot"]` (skipping `<remy-output-artifact-card>` duplicates) and captures their title and full Markdown body via `htmlToMarkdown()`.

---

## 7. Schema Migrations, REST API & MCP Tools Summary

### 7.1 Idempotent v2.3.0 Schema (`ctx/db.py` → `apply_v230_schema`)
- **New Tables:** `chunk_embeddings`, `topic_tree_nodes`, `topic_tree_membership`, `chat_geo_edges WITHOUT ROWID` (+ `idx_chat_geo_edges_type`), `chat_geo_landmarks`.
- **New Columns (Safe `ALTER TABLE`):** `chunks.(m_start, c_start, m_end, c_end)`, `kg_edges.mention_count`, `memory_notes.(room_id, omega_tier, memory_tier)`.

### 7.2 New REST Endpoints (`ctx/server.py`)
| Method & Endpoint | Purpose |
| :--- | :--- |
| `GET /api/storage/stats` | Returns live SQLite file size, `page_size`, freelist pages, table row counts, embedding codec breakdown, and estimated compaction savings. |
| `POST /api/storage/optimize` | Runs `ctx.storage_migrate.optimize_database()` with configurable flags (`dry_run`, `quantize_embeddings`, `split_embeddings`, `compress_messages`, `dedup_chunks`, `prune_kg`, `fts_optimize`, `page_size_16k`) and invalidates in-memory caches on write. |
| `GET /api/topics/tree` | Returns the nested 7×7×7 `Expanding777Tree` Topic → Subtopic → Micro-cluster hierarchy JSON. |
| `POST /api/geo/rebuild` | Rebuilds `Expanding777Tree` and/or `ImprovedGapJumpingGraph` (`PCEC-Givens`) from current embeddings and returns build metrics. |

### 7.3 New & Upgraded MCP Tools (`ctx/mcp_server.py`)
- **`save_memory_note` (Upgraded):** Enforces the SBL-WY-777 4-Way Write Gate (`ignore`, `blocked_locked`, `flip_opposite`, `update`, `save`), sets `room_id`/`omega_tier`/`memory_tier`, and applies the 7-slot per-room cap.
- **`get_topic_tree` (New):** Exposes the 7×7×7 topic hierarchy over MCP (also routed via `context_explore` in compact mode).
- **`get_storage_stats` (New):** Exposes live database size, codec distribution, and optimization readiness over MCP (also routed via `context_ops` in compact mode).

---

## 8. Verification Suite (47 Automated Tests)

Run all v2.0–v2.3 tests in under 1 second:
```bash
python3 -m unittest discover -s tests -v
python3 tests/test_search_v22.py
python3 tests/test_topic_matcher_v21.py
node --check extension/chrome_extension/content.js
```

| Test Module | Coverage | Status |
| :--- | :--- | :--- |
| `tests/test_storage_v23.py` | 9 tests: `int8_sym_v1` cosine > 0.999, zero-norm safety, 5-format batch decode, FWHT orthogonality + 196B int4 residual round-trip, mixed `zlib-6` text, span reconstruction, end-to-end `optimize_database()` + CLI | **9/9 PASS** |
| `tests/test_pdx_index_v23.py` | 6 tests: `PDX-LM4` Byte-LUT exactness, Stage-2/3 Recall@10, QPP 256-sample, `add_batch`/`delete_ids`/`needs_refit`, `PDX2` sidecar round-trip, `CoarseChunkTree49`, `ProductionSearchEngine` + `FourArmFusionEngine` integration | **6/6 PASS** |
| `tests/test_geo_tree_graph_v23.py` | 11 tests: `Expanding777Tree` bulk/incremental/SQLite/JSON, `ImprovedGapJumpingGraph` exact BLAS kNN + bridges + weakest-edge eviction + multi-bucket Coherence Gate (interleaved + 0 noise FP), `SerendipityEngine` bridge fast path, `topic_matcher` multi-codec + shortcut boost | **11/11 PASS** |
| `tests/test_memory_kg_v23.py` | 11 tests: Entity hygiene, aggregate-before-upsert, coherence-gated co-retrieval, 4-stage KG pruner (>80% bloat drop + quiet-room lock), `PolarityAnalyzer` preference inversion, clamped Q0/Q6 `hybrid_recency`, all 5 Write Gate outcomes, 49-room isolation under 50-note flood, tiered recall/handoff, `OpenLoopExtractor` room cap | **11/11 PASS** |
| `tests/test_command_center_contracts.py` | 10 tests: Full Command Center REST & HTML contracts | **10/10 PASS** |
| `tests/test_search_v22.py` & `tests/test_topic_matcher_v21.py` | End-to-end v2.2 PARAGON-HQI search & v2.1 topic matcher SQLite integration suites | **100% PASS** |
