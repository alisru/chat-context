# Native AI Platform Memory Systems vs. Chat Context (2026)

**Date:** December 7, 2026  
**Platforms Audited:** ChatGPT Memory (2026 rolling summary), Claude Memory & Projects, Gemini Memory / Saved Info, Cursor Memories & Rules, Windsurf (Devin Desktop) Cascade Memories & Rules.

---

## 1. Side-by-Side Comparison

| Platform | Storage Model | Documented / Observed Caps | Injection & Retrieval | Primary Failure Mode |
| :--- | :--- | :--- | :--- | :--- |
| **ChatGPT Memory** | Saved memories + Reference Chat History + June 2026 rolling Memory Summary | Undisclosed cap (raised 20% Feb 2025; doubled June 4, 2026) | System prompt injection + dynamic cross-chat retrieval | Silent write drops, "Chat Memory Full" after 20 msgs, 96% autonomous creation ([Unabyss](https://unabyss.com/blog/chatgpt-memory), [Whizi](https://whizi.io/resources/chatgpt-memory-full/)) |
| **Claude Memory & Projects** | Dynamic topic notes (24h synthesis) + Project files | 30 MB/file; 5 free projects; 10x RAG on paid | Full-context load shifting to chunked RAG tool | Unresolved contradictions across Project docs; lossy RAG fragments ([Sentra](https://www.sentra.app/articles/claude-projects)) |
| **Gemini Memory / Saved Info** | `Instructions for Gemini` + `Keep Activity` logs | **25-entry pool** on instructions; 3/18/36 mo logs | Top-25 pool + activity-backed recall | Hard cutoff past 25 entries; convoluted Takeout HTML trap ([r/GeminiAI](https://www.reddit.com/r/GeminiAI/comments/1rxu202/gemini_cannot_access_memories/)) |
| **Cursor Memories & Rules** | `.cursor/rules/*.mdc` (`AGENTS.md`) + per-project learned Memories | 500-line rule guidance; Notepads deprecated Oct 2025 | `alwaysApply`, `globs`, agent-selected, `@`-mention | Rules pushed out under context load; model ignores rules ([Cursor Forum](https://forum.cursor.com/t/cursorrules-getting-ignored/149416)) |
| **Windsurf (Devin Desktop)** | `.windsurf/rules/*.md` (`.devin/rules/`) + proprietary Cascade DB | **6,000 chars/rule, 12,000 total**; ~20-chat recall | Global > Workspace > `always_on` priority | Silent rule truncation past 12k chars; **lost Cascade DB** in June 2026 Devin rebrand ([r/windsurf](https://www.reddit.com/r/windsurf/comments/1u6p7nh/the_windsurf_devin_migration_didnt_carry_over_the/)) |

---

## 2. Top User Gripes & Failure Modes
1. **Silent Memory Truncation:** ChatGPT users hit *"Memory updated"* confirmations with nothing written or *"Chat Memory Full"* after 20 turns ([r/ChatGPT](https://www.reddit.com/r/ChatGPT/comments/1xb3qkk/the_recent_chat_memory_full_bug_hypothesis_for/)); Gemini silently drops instructions past 25 entries; Windsurf silently drops rules past 12,000 characters and forgets past ~20 chats ([r/windsurf](https://www.reddit.com/r/windsurf/comments/1rgbjcm/cascade_remembers_only_20_past_conversations/)).
2. **Context Poisoning & Lossy Summaries:** OpenAI and Anthropic's shift toward background compaction and lossy summaries breaks long-running continuity ([r/ChatGPTcomplaints](https://www.reddit.com/r/ChatGPTcomplaints/comments/1wlp8km/claudes_memory_system_was_mangled_to_ruin/)), while Cursor warns `MEMORIES.md` is vulnerable to memory poisoning from untrusted inputs ([past.dev](https://past.dev/blog/cursor-memory)).
3. **Vendor Lock-In & Export Pain:** When Windsurf rebranded to Devin Desktop in June 2026, proprietary Cascade memories failed to migrate with no export format ([r/windsurf](https://www.reddit.com/r/windsurf/comments/1u6p7nh/the_windsurf_devin_migration_didnt_carry_over_the/)). Gemini users face the Google Takeout trap where checking "Gemini" exports only Gems configs, hiding actual chats under `My Activity > Gemini Apps` in raw HTML ([r/GeminiAI](https://www.reddit.com/r/GeminiAI/comments/1w1gydi/how_to_actually_export_your_gemini_conversations/)).

---

## 3. How Chat Context Beats Every Native Memory System
* **Zero Silent Truncation:** No 25-entry, 12k-char, or 20-chat cliffs; full verbatim SQLite transcripts + deterministic `get_context_pack`, `get_digest`, and `get_chat(from_end=True)`.
* **Deterministic + Semantic Verification:** Hybrid FTS5 + vector search (`search_chats`) + `concept_evolution` lets any model verify exact code, quotes, and dates rather than guessing from opaque cloud summaries.
* **Bi-Temporal Fact Versioning:** Explicit `memory_notes` supersession (`supersede_memory_note`) preserves audit history without poisoning current recall.
* **Living Canvas Parity:** Captures and versions generated documents/code separately (`list_canvases`, `get_canvas`, `orphaned_canvases`).
* **True Cross-Vendor Portability:** One local SQLite database uniting Gemini, Claude, ChatGPT, Antigravity, and CLI agents with Markdown/HTML/JSON/ZIP exports.
