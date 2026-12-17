---
name: alethekanon-42
description: "Execute the 42-Vector Judgment Protocol — the multi-level identity matrix for measuring the gap between what an actor claims, what their group believes, what society expects, and what the data shows. Use this skill whenever the user asks to run the 42 protocol, apply the 42-vector tensor, measure the wisdom score, calculate the identity gap, run the blending gap analysis, check tribal vs universal alignment, or asks how far an actor is from objective truth. Also trigger when the user asks for a deep actor analysis that goes beyond the simple hypocrisy gap — including questions like 'what does their group actually believe vs what they say', 'how wide is the tribal gap', or 'what is their wisdom metric'. This protocol outputs: J^(42) tensor summary, four identity-level vectors, three gap measures (tribal, universal, hypocrisy), the Wisdom score W, and the Helxis decomposition (Bait/Cover/Intent) when deception is suspected. Always use this skill when layered identity analysis or actor integrity depth is requested."
---

# The 42-Vector Judgment Protocol

The J^(42) tensor is the formal instrument for measuring the **distance between what an actor says and what reality shows** — across four identity levels and ten question types. It is the mathematical substrate of Phase 3 (Source Integrity) and Phase 4 (Forensic Stress Test) in the Convergence Test.

The name comes from the tensor's index structure: **4 identity levels × 10 questions × 2 axes (υ, ψ) = 80 components**, projected to a 42-element effective space after symmetry reduction.

---

## The Four Identity Levels

Every actor operates simultaneously at four levels. The protocol scores each separately.

| Level | Notation | What it captures |
|---|---|---|
| 1 — Inherent Self | `Me` | What the actor personally believes and does in private |
| 2 — Group Self | `[Me]` | What the actor's in-group narrative says |
| 3 — Universal Self | `{Me}` | What the actor claims applies to all of society |
| 4 — Objective / Data | `(Data)` | What measurable outcomes and third-party data show |

**The protocol separates these.** Most moral analysis conflates Level 3 (stated universal claim) with Level 4 (actual data). This is where most sophisticated deception hides.

---

## The Ten Questions (Kanon)

For each level, apply all ten questions. Score each as a (υ, ψ) coordinate.

| # | Question | What to measure |
|---|---|---|
| 1 | Ideal Self — *"Should"* | What the actor says they personally should do |
| 2 | Pragmatic Self — *"Would"* | What the actor actually does under pressure |
| 3 | Ideal Tribe — *"Should"* | What the actor says their group should do |
| 4 | Pragmatic Tribe — *"Would"* | What the actor's group actually does |
| 5 | Ideal Society — *"Should"* | What the actor says all of society should do |
| 6 | Pragmatic Society — *"Would"* | What the actor predicts society will actually do |
| 7 | Judicial Reaction | How the actor reacts when others violate the stated rule |
| 8 | Perceived Judgment (Ideal) | How the actor believes they are *morally* judged by others |
| 9 | Perceived Judgment (Pragmatic) | How the actor believes they are *actually* judged |
| 10 | Internal Gap | The actor's own awareness of their inconsistency (self-knowledge) |

---

## Execution Protocol

### Step 1 — Define the Actor and Claim

State clearly:
- **Who is the actor?** (individual, institution, movement)
- **What is the claim?** The stated moral, policy, or value position being tested
- **What is the evidence standard?** (observed behaviour, stated policy, published data — pick one and hold it)

### Step 2 — Score Each Identity Level

For each of the four levels, score the average (υ, ψ) position using the Hegemonic Grid:

```
υ axis: +2 Everyone / +1 Others / 0 Neutral / -1 My group / -2 Only me
ψ axis: +2 Creating systemic value / +1 Proactive / 0 Neutral / -1 Passive / -2 Extracting/destroying
```

You do not need to score all 10 questions individually unless precision is required. For rapid analysis, score the level directly. For deep analysis, score all 10 and average.

**Format:**
```
Me    → (υ, ψ)
[Me]  → (υ, ψ)
{Me}  → (υ, ψ)
(Data)→ (υ, ψ)
```

### Step 3 — Calculate the Three Gap Vectors

**Tribal Gap** — How far does the actor's personal reality diverge from their in-group's narrative?
```
Δ_tribal = Me − [Me]
```
A large tribal gap means the actor privately operates differently from what their group claims — they may be performing group identity without internalising it.

**Universal Gap** — How far does the in-group narrative diverge from the universal claim?
```
Δ_universal = [Me] − {Me}
```
A large universal gap means the stated universal principle is not actually how the group behaves — it is a projection or aspiration, not a description.

**Hypocrisy Gap** — How far does the combined subjective position diverge from objective data?
```
ΔH = ‖ avg(Me, [Me], {Me}) − (Data) ‖
```

Thresholds:
- **ΔH < 0.3** → Pass — actor operates where they claim
- **0.3 ≤ ΔH < 0.7** → Conditional — partial integrity; idea must be evaluated separately
- **ΔH ≥ 0.7** → Fail — actor is a compromised carrier

### Step 4 — Calculate the Wisdom Score

```
W = 1 / (1 + ΔH)
```

| W value | Interpretation |
|---|---|
| W → 1.0 | High Wisdom — subjective belief aligned with objective reality |
| W ~ 0.5 | Moderate — partial alignment, significant blind spots |
| W → 0.0 | Low Wisdom — total misalignment; actor operates in self-constructed reality |

**Note:** W contracts the effective moral manifold. A low-W actor cannot navigate toward the Greater Good attractor even if they want to — their worldview scope prevents it.

### Step 5 — Apply Blending Weights (Final Vector)

Combine the four levels using default objective-dominant weights:

```
α = (Me: 0.1, [Me]: 0.1, {Me}: 0.2, Data: 0.6)

F_final = 0.1·Me + 0.1·[Me] + 0.2·{Me} + 0.6·(Data)
```

This produces the **true moral vector** of the actor — dominated by what data shows (60%), not by what they say (40% combined).

---

## Step 6 — Helxis Decomposition (Run when ΔH ≥ 0.3)

When the hypocrisy gap is significant, decompose the deception field into three components:

| Component | Question to answer |
|---|---|
| **Bait** | Who does the emotional framing claim to help? Name the sympathetic beneficiary. |
| **Cover** | What universal moral principle is invoked to justify it? |
| **Intent** | Who actually receives the value, money, or power in the outcome? |

**Detection criterion:** If Cover and Intent are anti-aligned — the moral justification points in the opposite direction from the actual outcome — **Helxis detected**. This is not ordinary hypocrisy. It is structured deception where the moral architecture was built specifically to conceal the extraction.

Flag as: `Helxis: [Bait] → [Cover] → actual beneficiary: [Intent]`

---

## Output Format

```
## 42-Vector Analysis: [Actor / Claim]

**Evidence standard:** [stated standard]

### Identity Level Scores
Me     → (υ, ψ) = [values]
[Me]   → (υ, ψ) = [values]
{Me}   → (υ, ψ) = [values]
(Data) → (υ, ψ) = [values]

### Gap Measures
Δ_tribal    = [value] — [brief interpretation]
Δ_universal = [value] — [brief interpretation]
ΔH          = [value] → [Pass / Conditional / Fail]

### Wisdom Score
W = [value] — [High / Moderate / Low]

### Blending-Weighted Final Vector
F_final = (υ, ψ) = [values]
Zone: [Greater Good / Greatest Lie / Lesser Good / Greater Evil / intermediate]

### Helxis Check [run if ΔH ≥ 0.3]
Bait:   [sympathetic beneficiary named in framing]
Cover:  [universal moral principle invoked]
Intent: [actual beneficiary of outcome]
Status: [Helxis detected / Not detected]

### Summary
[One sentence. No moralising. Report the geometry only.]
```

---

## Key Configurations

**Low ΔH, low W:** The actor genuinely believes their position but is systematically disconnected from data. Not malicious — epistemically sealed. The worldview scope (c²) is near zero; all information is filtered through a rigid frame.

**High ΔH, high W:** The actor *knows* the gap exists. This is the configuration of deliberate hypocrisy. High-W actors who show high ΔH are not confused — they are calculating.

**Tribal gap >> Universal gap:** The actor's personal behaviour diverges sharply from their group's narrative, but their group's narrative roughly matches their stated universal claims. The actor is performing identity — they don't believe what their group says, but they use it strategically.

**Universal gap >> Tribal gap:** The actor and their group behave consistently with each other, but their stated universal principle is wildly different from how they actually operate. The universal claim is purely rhetorical — a projection onto others that neither the actor nor their group follows.

**Helxis with Cover perfectly aligned to Greater Good (+1,+1):** The most dangerous configuration. The moral justification is maximally appealing, the stated beneficiary is sympathetic, and the actual beneficiary is the actor or their group. The architecture was engineered specifically to resist the hypocrisy gap test — because the cover is technically sincere while the outcome is extractive.

---

## Relationship to Other Protocols

- **Convergence Test (Phase 3):** The 42-Vector protocol *is* Phase 3 executed in full. For rapid convergence tests, ΔH alone suffices. For deep actor analysis, run all four levels.
- **Convergence Test (Phase 4):** The Helxis decomposition *is* Phase 4's Bait/Switch check, formalised.
- **Fake Maximiser test:** A Fake Maximiser typically scores (Data) at (−υ, −ψ) while {Me} scores (+υ, +ψ). The Data layer shows systematic underperformance against stated goals. W may be high (the actor is not self-deceived) — making the pattern deliberate rather than structural.
