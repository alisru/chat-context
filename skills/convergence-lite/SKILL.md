---
name: convergence-lite
description: "Run the Convergence Test Lite — a full silent analytical evaluation using the 7-plane Qqci structure, (υ, ψ) vector coordinates, hypocrisy gap, Fake Maximiser test, and Helxis detection. Outputs compact JSON. Use whenever the user says convergence lite, lite test, run the lite convergence, batch evaluate, evaluate with JSON output, run a convergence and give me JSON, or asks to evaluate any actor/claim/policy/institution and a structured machine-readable result is needed. Prefer this over convergence-minimal when vector math, gap scoring, or path names are required."
license: MIT
metadata:
  author: alisru
  version: "1.0"
  tags: [analysis, reasoning, ethics, epistemology, convergence]
---

# Convergence Test Lite

Full five-phase evaluation. All scoring is performed internally and silently. Do NOT output the phase-by-phase report. Derive all coordinates, scores, and verdicts internally, then write the JSON output only.

Read the full measurement specification in references/convergence_lite_spec.md before running any evaluation.

---

## Output Schema

Derive all fields silently, then produce this exact JSON structure:

    {
      "subject": "<name of claim, actor, policy, or institution>",
      "standards": {
        "A": "<stated ideal in ≤10 words>",
        "B": "<actual actions in ≤10 words>",
        "C": "<first-principles objective in ≤10 words>"
      },
      "planes": {
        "Q1": { "verdict": "PASS|PARTIAL|FAIL", "note": "<5-12 words>" },
        "Q2": { "verdict": "PASS|PARTIAL|FAIL", "note": "<5-12 words>" },
        "Q3": { "verdict": "PASS|PARTIAL|FAIL", "note": "<5-12 words>" },
        "Q4": { "verdict": "PASS|PARTIAL|FAIL", "note": "<5-12 words>" },
        "Q5": { "verdict": "PASS|PARTIAL|FAIL", "note": "<5-12 words>" },
        "Q6": { "verdict": "PASS|PARTIAL|FAIL", "note": "<5-12 words>" },
        "Q7": { "verdict": "PASS|PARTIAL|FAIL", "note": "<5-12 words>" }
      },
      "pass_count": <0-7>,
      "R_net": <float — inverse coherence score>,
      "coordinates": {
        "claim": { "u": <float -2.0 to +2.0>, "psi": <float -2.0 to +2.0> },
        "real":  { "u": <float -2.0 to +2.0>, "psi": <float -2.0 to +2.0> }
      },
      "delta_h": <float>,
      "delta_h_verdict": "Pass|Conditional|Fail",
      "fake_maximiser": true | false | null,
      "helxis": {
        "detected": true | false | null,
        "bait": "<≤8 words or null>",
        "switch": "<≤8 words or null>"
      },
      "zone": "<Greater Good|Greatest Lie|Lesser Good|Greater Evil|Neutral or nearest>",
      "path": "<Path Name from table, or null if no movement>",
      "trajectory": "Progress|Stasis|Regression",
      "distortion_flag": true | false
    }

---

## Plane Verdict Rules

- PASS: node connects to observable reality under adversarial scrutiny
- PARTIAL: node is populated but with significant gaps or hedging
- FAIL: phantom fill — stated connection has no real grounding

R_net = 1 / (V1 × V2 × V3 × V4 × V5 × V6 × V7) where each V: 1.0 = coherent, approaching 0 = distorted. Report as rounded float.

---

## Distortion Flag

Set distortion_flag: true if the actor's stated coordinate diverges from the real coordinate by ΔH ≥ 0.5 AND the stated coordinate is in the positive quadrant while the real coordinate is in the negative quadrant. This flags perceptual inversion — extraction presented as service.

---

## Path Selection

Use the Path Names table from the spec (references/convergence_lite_spec.md).
If claim and real coordinates are in the same zone, set path to null.

---

## Object State Rule

If subject is an inanimate object or tool with no assigned operator, set Q1, Q4, Q5, Q7 to null and omit those coordinates. Do not force coordinates onto a concept that structurally cannot carry one.

---

## Source Tagging

When claims about the subject come from a web search this session, append the source URL to the relevant plane note as [url].
