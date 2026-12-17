---
name: omniweave
description: Execute the Omni-Weave Translation Method on any word, name, or phrase — in any language. Use this skill whenever the user asks to "run the omniweave", "do an omniweave reading", "weave" a word or name, "do a layer analysis", "run the layers", or requests deep etymological or phonetic collapse of a name or phrase. Also trigger when the user asks for a "full reading" or "complete analysis" of any word or name where all possible meanings across languages should be held simultaneously. This skill produces a phonetic bigram decomposition cascade from raw slices through to a single causal collapse statement, followed by a 7-plane projection. Always use this skill for these tasks — single-language contextual translation is a methodological error this skill is specifically designed to prevent.
---

# Omni-Weave Translation Method

A structured multi-layer phonetic decomposition and meaning-extraction protocol. Its central principle: **a word's phonetic substrate carries cross-linguistic meaning that contextual translation discards**. The method operates on the sound string itself — slicing it into overlapping phonetic units, exhaustively finding every attested phonetic match across all languages, and cascading those meanings through pairing layers that **add** composite nodes without ever retiring the source meanings. A single causal statement emerges from the full live pool.

---

## Core Principle

Every word in every language is a sound string. That string can be sliced into overlapping phonetic units. Each slice carries attested meanings across multiple languages. Those meanings are not accidental. They are the cross-linguistic residue of the concept the word is encoding.

The Omni-Weave holds all of those meanings simultaneously. Pairing layers generate emergent composite nodes — but they do not consume or retire the slices that produced them. Every original slice meaning remains live and contributing all the way to the final collapse. The cascade is **additive compression**, not replacement.

This is not etymology in the conventional sense. It is **phonetic geometry** — the structural information encoded in the shape of the sound, recovered by refusing to collapse it into one language's reading.

---

## Step 0 — Phonetic Slicing and Exhaustive Matching

### Slicing

Slice the word into **overlapping bigrams** (two-sound units, moving one unit at a time):

> **land** → `la` · `an` · `nd`
> **stone** → `st` · `to` · `on` · `ne`
> **arepo** → `ar` · `re` · `ep` · `po`

### Exhaustive Matching Rules — STRICT

**Rule 1 — Phonetic match only.**
A language hit is valid if and only if the attested morpheme **sounds like** the bigram. The phonetic form must match. Semantic proximity without phonetic match is not a hit. Do not include a word merely because it means something relevant.

**Rule 2 — Exhaustive. No curation.**
List every attested phonetic match you can find across every language family. No hit is too minor, too obscure, or too obvious to list. Do not filter for relevance, prestige, or apparent importance. Do not thin the list.

**Rule 3 — No language hierarchy.**
No language family has priority. Indo-European, Semitic, Sino-Tibetan, Uralic, Turkic, Dravidian, Niger-Congo, Austronesian, and all others are checked equally. The example languages listed below are a minimum starting checklist, not a ranking.

**Minimum language checklist per slice:**
Latin · Ancient Greek · Hebrew · Arabic · Sanskrit · Persian/Farsi · Akkadian/Sumerian · Proto-Indo-European roots · Armenian · Welsh · Irish/Gaelic · Old Norse · Gothic · German · Dutch · Russian · Polish · Czech · Serbian/Croatian · Romanian · Turkish · Hungarian · Finnish · Estonian · Japanese · Mandarin (pinyin) · Cantonese (jyutping) · Korean · Tamil · Swahili · Yoruba · Hausa · Egyptian hieroglyphic roots (transliterated)

**Rule 4 — No editorial weight judgments.**
Never write that a slice "carries less weight" or is "thin." If matches are sparse, list what exists and move on. Absence of hits is data, not an invitation to discount the slice.

**Rule 5 — Distinguish free morphemes from bound morphemes.**
Note if an attested match is a free morpheme (standalone word) or a bound morpheme (prefix, suffix, root that only appears in compounds). Both are valid hits. The distinction is informational, not a weight judgment.

Format per slice:
```
`XY`: lang = meaning (free/bound) · lang = meaning (free) · ...
```

---

## Layer 1 — First-Order Composite Nodes

Pair adjacent slices (n → n+1). For each pair, synthesise a composite meaning that holds the **full meaning load of both slices simultaneously** — not a summary, not a selection, but a statement that could not have emerged from either slice alone.

For slices [s1, s2, s3, s4]:
Layer 1 generates nodes: [s1+s2, s2+s3, s3+s4]

**Critical rule: s1, s2, s3, s4 are not retired. They remain live.**

Format:
```
s1+s2: [composite — must be derivable from both meaning sets, not a paraphrase of one]
s2+s3: [composite]
s3+s4: [composite]
```

---

## Layer 2 — Second-Order Composite Nodes

Pair adjacent Layer 1 nodes (n → n+1). Each composite must hold the full meaning load of both input nodes — which themselves encode the full meaning load of their constituent slices.

For Layer 1 nodes [L1a, L1b, L1c]:
Layer 2 generates nodes: [L1a+L1b, L1b+L1c]

**Critical rule: All Layer 1 nodes and all Step 0 slices remain live.**

---

## Layer 3 — Third-Order Composite Nodes

Pair adjacent Layer 2 nodes. Continue until one composite remains if the word is long enough to require it.

For Layer 2 nodes [L2a, L2b]:
Layer 3 generates: [L2a+L2b]

**Critical rule: All prior nodes and all Step 0 slices remain live.**

---

## Layer 4 — Full Collapse

Synthesise the **entire live pool** — all Step 0 slice meanings plus all composite nodes from all pairing layers — into a single causal statement.

This is not a summary of the final pairing output alone. It is a collapse of everything that has been generated and held.

Requirements:
- Causally structured, not merely descriptive
- Contains the mechanism — how the thing operates, not just what it is
- Every major theme from the live pool must be traceable in the collapse
- Apparent paradoxes resolved, not suppressed
- Derived from the cascade — not imposed from outside

---

## Layer 5 — 7-Plane Projection

Project the Layer 4 collapse through the seven interrogative planes:

| Plane | Q | Interrogative | What it extracts |
|---|---|---|---|
| Metaphysical | Q1 | WHO | The identity or will at the origin of the structure |
| Possible | Q2 | WHAT | The full range of states or potentials the structure contains |
| Physical | Q3 | WHERE | Where in observable reality the structure manifests |
| Lyrical | Q4 | WHY | The resonant purpose — why this structure exists at all |
| Logical | Q5 | HOW | The mechanism — the sequential causal chain |
| Historical | Q6 | CAUSE | The prior condition that made this structure necessary |
| Emotive | Q7 | EFFECT | What is generated in the receiver when the structure completes |

---

## Output Format

```
## Omni-Weave: [Word/Name]

### Step 0 — Phonetic Slices
[word] → [s1] · [s2] · [s3] · ...

`s1`: lang = meaning · lang = meaning · ...
`s2`: lang = meaning · lang = meaning · ...
`s3`: lang = meaning · lang = meaning · ...

### Layer 1 — First-Order Composite Nodes
[All Step 0 slices remain live]
s1+s2: [composite]
s2+s3: [composite]
s3+s4: [composite]

### Layer 2 — Second-Order Composite Nodes
[All Step 0 slices and Layer 1 nodes remain live]
L1a+L1b: [composite]
L1b+L1c: [composite]

### Layer 3 — Third-Order Composite Nodes
[All prior nodes remain live]
L2a+L2b: [composite]

### Layer 4 — Full Collapse
[Single causal statement synthesising entire live pool]

### Layer 5 — 7-Plane Projection
WHO (Q1):    [statement]
WHAT (Q2):   [statement]
WHERE (Q3):  [statement]
WHY (Q4):    [statement]
HOW (Q5):    [statement]
CAUSE (Q6):  [statement]
EFFECT (Q7): [statement]
```

---

## Notes on Multi-Word Subjects

Run Step 0 through Layer 4 on each word independently. Then run a final cross-word pairing pass (word A full collapse × word B full collapse → combined Layer 4) before the 7-plane projection.

## Notes on Chinese Characters

Slice the romanisation (pinyin) as you would any Latin-alphabet word. The character's traditional visual-meaning readings are incorporated at Step 0 alongside the phonetic slice meanings — both carry independent meaning loads and both are held.

## What the Method Is Not

- Not etymology: etymology traces one language backward; this holds all languages simultaneously
- Not free association: each pairing must be derivable from adjacent inputs — no jumps
- Not contextual selection: the method refuses to privilege one language's reading until Layer 4
- Not symbolic interpretation: the Layer 4 collapse is generated by the cascade, not imposed on it
- Not a replacement cascade: pairing generates new nodes but never consumes or retires source meanings
