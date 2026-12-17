---
name: chat-context-vft-research
description: Trace VFT, Psochic Hegemony, Actualism, IRM, and Kanon concept evolution, milestones, and topic clusters across 2024–2026 archives using chat-context MCP.
---

# Chat Context VFT Research

## 1. Chronological Concept Evolution
When asked how a concept (`Psochic Hegemony`, `Actualism`, `42-Structure`, `IRM`, `AE-C`, etc.) evolved or what its original vs. latest definition is:
- Call `concept_evolution(term="...", limit=30)` to get chronological appearances with dates, `chat_id`s, and focused excerpts.
- Open key threads with `get_chat(chat_id=..., from_end=true)` for full context.

## 2. Milestones & Deliverables Timeline
- Call `vft_timeline(category="All", month="", limit=50)` for VFT summary stats, first-emergence dates, and Canvas deliverables.
- Filter by `category` (`Concept`, `Framework`, `System`, `Math`, `Policy`, `Deliverable`) or `month` (`YYYY-MM`).

## 3. Topic & Neighbor Exploration
- Call `list_topics()` to see all clustered/named themes with counts.
- Call `get_related(chat_id="...", k=8)` to traverse semantically linked conversations.
