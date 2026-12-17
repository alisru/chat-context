---
name: convergence-minimal
description: "Run a fast minimal convergence test — binary PASS/FAIL scan across 7 planes with Grid coordinate and verdict. Trigger on: quick convergence test, fast convergence, minimal convergence, binary convergence, convergence-minimal, quick scan, fast scan, run a quick test on this. Use when speed matters over depth. For full five-phase structural analysis with drilling, hypocrisy gap, and forensic stress test, use convergence-test instead."
license: MIT
metadata:
  author: alisru
  version: "1.0"
  tags: [analysis, reasoning, ethics, epistemology]
---

# Convergence Minimal — Binary 7-Plane Scan

Fast structural scan. No drilling. No sub-planes. Binary verdict per plane, one Grid coordinate, one verdict line.

---

## The 7 Planes

| # | Plane | Interrogative | Pass condition |
|---|---|---|---|
| Q1 | Metaphysical | WHO? | Stated beneficiary matches actual beneficiary |
| Q2 | Possible | WHAT? | Failure modes acknowledged, not suppressed |
| Q3 | Physical | WHERE? | Concrete, falsifiable physical prediction exists |
| Q4 | Lyrical | WHY? | Narrative honest; does not require obfuscation to hold |
| Q5 | Logical | HOW? | Causal chain holds under load |
| Q6 | Historical | CAUSE? | Origin acknowledged; history not erased to appear novel |
| Q7 | Emotive | EFFECT? | Emotional payload matches stated intent |

---

## Grid Axes

**υ (who benefits):** +2 Everyone · +1 Others · 0 Neutral · −1 My group · −2 Only me

**ψ (energy direction):** +2 Creating systemic value · +1 Proactive · 0 Neutral · −1 Withholding · −2 Destroying / extracting

**Zone anchors at ±1:** Greater Good (+1,+1) · Greatest Lie (−1,+1) · Lesser Good (+1,−1) · Greater Evil (−1,−1)

---

## Output Format

```
## Convergence Scan: [Subject]

| Plane | Result | Note |
|---|---|---|
| Q1 WHO | PASS / FAIL | one clause |
| Q2 WHAT | PASS / FAIL | one clause |
| Q3 WHERE | PASS / FAIL | one clause |
| Q4 WHY | PASS / FAIL | one clause |
| Q5 HOW | PASS / FAIL | one clause |
| Q6 CAUSE | PASS / FAIL | one clause |
| Q7 EFFECT | PASS / FAIL | one clause |

Score: n/7 · Grid: (υ, ψ) → [zone anchor] · Verdict: [one sentence, no moralising]
```

---

## Rules

- One clause per plane. No paragraphs.
- FAIL on any plane that cannot produce a real observable connection to the next interrogative.
- Grid coordinate is calculated from actual observed behaviour, not stated intent.
- If stated position and calculated coordinate diverge near the self-end (υ < −0.5): flag Perceptual Inversion — extraction reading as strength, cruelty reading as protection.
- No moralising. Map only.
- If depth is needed, defer to convergence-test.
