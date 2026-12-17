---
name: orbcat
description: "Master orchestrator for the ORBCAT (Operational Realism-Based Cognitive Actualism Teleology) Bible translation, reflection, and lexicon pipeline. Use on every scheduled 'Cycle Bible translation pipeline' run, whenever translating scripture, auditing chapters, or writing operational reflections and lexicon entries."
---
# ORBCAT Master Pipeline Orchestrator

Master workflow skill for the Action-Effect Bible Translation Project under **Operational Realism–Based Cognitive Actualism Teleology (ORBCAT)**: "God is teaching minds how to think."

## Summary

This skill keeps the **3-Phase Action–Effect Translation Pipeline** strictly on track, enforces the **<= 120 ALIVE** agent roster cap and Wave 1 Pre-Flight Culled Gate, prevents lazy stubbing or format drift, and ensures the correct project skills and active volume documents are used for every run.

## When to Use

- On every automated scheduled execution of "Cycle Bible translation pipeline".
- Whenever translating biblical chapters, auditing completed chapters, or writing/updating operational reflections and lexicon entries.

## Mandatory Skill Chaining

Load the exact project skills for the pipeline:

- `reflect`, `name-determination`, `action-effect-translation`, `pub-test`, `learn`, `epistemic-process-persona`, `agent-breeding-lineage` (and `seven-planes-tensor` when needed).

## Canonical Clean Repository (Google Drive)

Always read the active document IDs from `MASTER_ACTION_EFFECT_TRANSLATION_PROJECT_PLAN.md` (`17qlqN7yU1LJnh5obyFXG0sVPyJakZd9tRXfMD8cmGUg`):

- **Project Plan & State Tracker**: `MASTER_ACTION_EFFECT_TRANSLATION_PROJECT_PLAN.md`
- **Pipeline Run Log**: `ORBCAT_PIPELINE_RUN_LOG.md`
- **Agent Lineage & Metabolism**: `ORBCAT_AGENT_LINEAGE_AND_METABOLISM.md`
- **Active Reflections Volume**: `NEW_ORBCAT_REFLECTIONS_VOL4.md` (Entries 1232+; Vol. 1–3 archived at capacity)
- **Active Lexicon Volume**: `NEW_ORBCAT_LEXICON_VOL3.md` (Entries 1041+; Vol. 1–2 archived at capacity)
- **Name De-Nominalization Registry**: `NAME_DE_NOMINALIZATION_REGISTRY.md`
- **Per-Book Translation Docs**: Dedicated Main ORDER and B1 CEFR Google Docs for each biblical book (never append a new book to an earlier book's file).

## 3-Phase Execution Rules

1. **Phase 1 (2-Wave Cook-Off & Word/Name Reflection)**: Work in batches of 5–8 words/names in strict verse order. Wave 1 (Houses 1–3) must run the **Pre-Flight Culled Gate** before submitting; Wave 2 (House 4) scrubs all Gate 1–7 leaks before sequential Drive writes. Enforce the `<= 120 ALIVE` roster cap.
2. **Phase 2 (Whole-Clause Chapter Translation)**: Synthesize the full active chapter strictly from verified Phase 1 Reflections, Lexicon, and Name Registry into BOTH Main ORDER and B1 CEFR editions via sequential `docs_agent:call`.
3. **Phase 3 (House 4 Watchful Audit & Certification)**: Audit every clause of both editions against all 7 Zero-Leak Gates and `@pub-test` clarity, patch flagged verses sequentially, update Food/culling/breeding, certify the chapter, and advance to Phase 1 for the next chapter.

## Non-Negotiable Reflection & Lexicon Standard (WATER Entry 2 Benchmark)

Every Reflection entry requires all 6 parts (Root & Historical Grounding, Action of Existence/Use, Concrete Physical Process, Epistemic Triad, Causal Process Tree, 4-Plane Isomorphic Breakdown) plus Core Point and 3–5 Plain Modern / B1 CEFR Translations. Every Lexicon entry requires full 7-Plane **ORDER vs. CHAOS** tables (Q1–Q7) with zero boilerplate and zero LaTeX.
