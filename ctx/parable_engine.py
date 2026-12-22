#!/usr/bin/env python3
"""
Gen-4 Agent 07 (20M/80F Parableic 8-Vertex Engine)
Unified High-Throughput Molecular-Biophysical Parableic 8-Vertex Engine.

Dialectical Unification across Phase 1 Empirical Champions:
  - Speed & Proofreading Backbone (G3-A2):
      1. CRISPR_PAM_SEED: Strict O(L) PAM pre-key gate dissociating neutral prose as `is`
         before deep matching or target extraction.
      2. KINETIC_PROOFREADING: Hopfield/Ninio multi-stage early-exit checkpoints with
         single-pass tokenization and flag-gated operator dispatch.
  - Molecular & Physical Perturbation Mechanisms (G3-A6 + G3-A7):
      3. DNA_MISMATCH_REPAIR: MutS/MutL lesion-excision vs. functional-inhibition
         discrimination on `<PREVENT> <NP> (from|against) <target>` frames (including
         1st-person object discrimination on unknown gerunds) + strong prohibition excision.
      4. CHEMICAL_PH_BUFFERING: Henderson-Hasselbalch conjugate perturbation buffering
         neutralizing downstream failure/instability perturbations into `can_be` (and
         inverting negated buffers to `cant_be`) in a unified single-pass O(L) gate.
      5. RNA_RIBOSWITCH: Co-transcriptional leading concessive/contrastive cleavage and
         mid-sentence pivot/consequence cleavage (`, but/yet/however/so/therefore/thus`)
         with right-hand dominance.
      6. TCELL_TWO_SIGNAL: Immunological co-stimulation & anergy quarantine rejecting
         assistant offers/questions and third-party reported speech.
  - Multi-Turn Epigenetic, Scaffold & Scale-Invariant Memory (G3-A2 + G3-A6 + G3-A7):
      7. HISTONE_CHROMATIN: Two-tier epigenetic chromatin marks (stable methylated hard
         commitments/constraints vs. labile acetylated tentative clues) with log-time
         persistence for methylated loci across 4-to-400+ turn horizons.
      8. BISTABLE_HYSTERESIS: Ultrasensitive asymmetric enter/exit thresholds locking
         methylated `will_be`/`is_not` states against weak `may_be` noise while allowing
         sharp irreversible retirement on high-gain opposing signals.
      9. UBIQUITIN_DEGRON: Poly-ubiquitination of cancelled commitments and lazy proteasome
         sweeps evicting degraded nodes and expired synaptic tags to preserve O(1) buckets.
     10. MAPK_SCAFFOLD: Ste5-like molecular scaffold complexes combining BLUE-cancellation
         epitope handoff and co-occurrence tethering, strictly insulated to GREEN pivots.
     11. STC_AMPK_SENSING:
         - AMPK: Cooperative supply-vs-demand ratio checkpoint (negated/positive sufficiency,
           lexical deficits, depleted supply, scarcity/excess ratios, exceed-resource verbs).
         - STC: Frey-Morris decaying synaptic tags on weak early clues retroactively
           captured into `consolidated_tags` by strong methylated decisions.
     12. I1_FFL_FOLD_CHANGE: Incoherent feed-forward loop (fast specificity activator /
         slow session-scale repressor + Weber-Fechner log-time compression).
     13. RG_SPINGLASS_PHYSARUM: RG fixed-point coarse-graining to the 8 Parables vertices,
         Spin-Glass frustration energy over unresolved contradictions, and Physarum
         least-action edge pruning keeping highest-conductance tethers.

Hard Constraints Honored:
  - ZERO LLM calls, ZERO network calls, pure Python stdlib only.
  - ZERO hardcoded benchmark strings, chat IDs, or chat titles.
"""
from __future__ import annotations

import math
import re
from functools import lru_cache
from typing import Any

# =============================================================================
# 0. Declared Natural & Physical Laws Implemented as Active Algorithms
# =============================================================================
NATURAL_FACTORS: list[str] = [
    "CRISPR_PAM_SEED",
    "KINETIC_PROOFREADING",
    "RNA_RIBOSWITCH",
    "TCELL_TWO_SIGNAL",
    "DNA_MISMATCH_REPAIR",
    "CHEMICAL_PH_BUFFERING",
    "STC_AMPK_SENSING",
    "HISTONE_CHROMATIN",
    "BISTABLE_HYSTERESIS",
    "MAPK_SCAFFOLD",
    "I1_FFL_FOLD_CHANGE",
    "UBIQUITIN_DEGRON",
    "RG_SPINGLASS_PHYSARUM",
]

# =============================================================================
# 1. Canonical Parables 8-Vertex Geometry, Hysteresis & I1-FFL Parameters
# =============================================================================
VERTEX_COORDS: dict[str, tuple[float, float, float]] = {
    "is":       ( 0.0,  0.0, 0.0),
    "will_be":  ( 1.0,  1.0, 1.0),
    "can_be":   ( 1.0,  1.0, 0.5),
    "may_be":   ( 1.0, -1.0, 0.5),
    "is_like":  ( 1.0, -1.0, 1.0),
    "cant_be":  (-1.0,  1.0, 0.5),
    "is_not":   (-1.0,  1.0, 1.0),
    "wont_be":  (-1.0, -1.0, 0.5),
    "was_like": (-1.0, -1.0, 1.0),
}

VERTEX_DECAY: dict[str, float] = {
    "will_be":  0.04,
    "is_not":   0.04,
    "cant_be":  0.05,
    "wont_be":  0.05,
    "can_be":   0.07,
    "is_like":  0.08,
    "was_like": 0.09,
    "may_be":   0.12,
    "is":       0.50,
}

# HISTONE_CHROMATIN: Two-tier epigenetic marks (stable methylation vs. labile acetylation)
CHROMATIN_TIER: dict[str, str] = {
    "will_be":  "methylated",
    "is_not":   "methylated",
    "cant_be":  "methylated",
    "wont_be":  "methylated",
    "can_be":   "acetylated",
    "may_be":   "acetylated",
    "is_like":  "acetylated",
    "was_like": "acetylated",
    "is":       "unmarked",
}

# I1-FFL, Hill-Affinity, STC & Ubiquitin Degron parameters
HILL_KD = 0.70
HILL_N = 2.0
HILL_THRESHOLD = 0.40
STC_CAPTURE_THRESHOLD = 0.35
DEGRON_MAX_AGE_TURNS = 20
SCAFFOLD_ATTENUATION = 0.88
MAX_RECEPTOR_OCCUPANTS = 4
MAX_SCAFFOLD_NEIGHBORS = 6
MAX_CLAUSES_PER_TURN = 18
MAX_TURN_CHARS = 2400

# Bistable Hysteresis asymmetric thresholds (enter < exit)
HYSTERESIS_LOCK_ENTER = 0.80
HYSTERESIS_FLIP_EXIT = 0.85

# M1 4-Color + Diagonal Tether Rules: (earlier_vertex, later_vertex) -> (bucket, color)
TETHER_RULES: dict[tuple[str, str], tuple[str, str]] = {
    # BLUE — Scoping / Cancellation (retirement of commitment)
    ("will_be", "is_not"):   ("cancelled", "BLUE"),
    ("will_be", "wont_be"):  ("cancelled", "BLUE"),
    ("is_not",  "will_be"):  ("cancelled", "BLUE"),
    # RED — Contradiction / Tension
    ("will_be", "cant_be"):  ("tensions", "RED"),
    ("cant_be", "will_be"):  ("tensions", "RED"),
    ("is_like", "wont_be"):  ("tensions", "RED"),
    ("wont_be", "is_like"):  ("tensions", "RED"),
    # GREEN — Constraint-to-Possibility Pivot
    ("is_not",  "can_be"):   ("pivots", "GREEN"),
    ("can_be",  "is_not"):   ("pivots", "GREEN"),
    ("was_like", "may_be"):  ("pivots", "GREEN"),
    ("may_be",  "was_like"): ("pivots", "GREEN"),
    # MAGENTA — Analogy Support / Regression Guard
    ("was_like", "cant_be"): ("regressions", "MAGENTA"),
    ("cant_be", "was_like"): ("regressions", "MAGENTA"),
    ("is_like",  "can_be"):  ("regressions", "MAGENTA"),
    # DIAGONAL — Primary Diagonal Oppositions across `is`
    ("can_be",  "wont_be"):  ("diagonal_oppositions", "DIAGONAL"),
    ("wont_be", "can_be"):   ("diagonal_oppositions", "DIAGONAL"),
    ("cant_be", "may_be"):   ("diagonal_oppositions", "DIAGONAL"),
    ("may_be",  "cant_be"):  ("diagonal_oppositions", "DIAGONAL"),
}

# =============================================================================
# 2. Compact AEC-First Invariant Families & Compositional Operator Lexicon
# =============================================================================

AEC_REMOVE: frozenset[str] = frozenset({
    "drop", "remov", "rip", "ax", "axe", "elimin", "eliminat", "purg", "kill",
    "delet", "strip", "ban", "forbid", "ditch", "nuk", "discard", "excis",
    "scrap", "forget", "abolish", "uninstall", "decommiss", "decommission",
    "sunset", "retir", "jettison", "eradic", "eradicat", "obliter", "obliterat",
    "expung", "cut", "shed", "chuck", "bin", "disabl", "forgo", "abandon",
    "termin", "terminat", "prun", "exclud", "omit", "deprecat", "dismantl",
    "teardown", "eject", "revok", "repeal", "scrub", "wip", "clear", "purge",
    "evict", "flush", "reap", "cull", "trim", "slash", "shun", "eschew",
    "reject", "withdraw", "retract", "suppress", "redact", "sanitiz", "cleanse",
})

AEC_BLOCK: frozenset[str] = frozenset({
    "imposs", "impossibl", "unabl", "deadlock", "oom", "crash", "hang",
    "freez", "stall", "fail", "break", "brok", "broken", "bottleneck",
    "overflow", "leak", "leaki", "explod", "chok", "timeout", "exceed",
    "starv", "thrash", "corrupt", "panic", "segfault", "unus", "unusabl",
    "infeas", "infeasibl", "unviabl", "incompat", "incompatibl", "block",
    "stuck", "unwork", "unworkabl", "prohibit", "insurmount", "overwhelm",
    "exhaust", "satur", "saturat", "throttl", "blow", "blown", "halt",
    "unsupport", "unavail", "unavailabl", "restrict", "conflict",
    "constraint", "deni", "invalid", "malform", "unreliabl", "brittl",
    "congest", "bloat", "regress", "mismatch", "blocker",
    "unachiev", "unachievabl", "unattain", "unattainabl", "untenabl",
    "impractic", "impracticabl", "incapabl", "inoperabl",
    # General failure / instability / cascade states (RNA_RIBOSWITCH + AEC_BLOCK)
    "meltdown", "cascad", "spiral", "wedg", "degrad", "overload",
    "outag", "downtim", "collaps", "lockup", "contention", "backpressur",
    "flood", "storm", "unrespons", "unreach",
})

AEC_COMMIT: frozenset[str] = frozenset({
    "build", "ship", "migrat", "deploy", "preserv", "keep", "maintain",
    "encrypt", "valid", "validat", "adopt", "enforc", "implement", "creat",
    "launch", "deliv", "releas", "standard", "standardiz", "lock", "guarante", "ensur",
    "verif", "retain", "priorit", "commit", "integr", "integrat", "architect",
    "construct", "establish", "protect", "secur", "backup", "harden",
    "pin", "persist", "stor", "sav", "writ", "compil", "serv", "host",
    "switch", "mov", "upgrad", "replac", "stick", "transiti", "transition",
    "consolid", "consolidat", "roll", "pivot", "enabl", "rewrit", "refactor",
})

AEC_CAPABLE: frozenset[str] = frozenset({
    "capabl", "support", "abl", "feasibl", "possibl", "allow", "enabl",
    "handl", "scal", "optim", "fit", "run", "manag", "accommod", "accommodat",
    "sustain", "toler", "tolerat", "process", "execut", "perform", "achiev",
    "achievabl", "attain", "attainabl", "satisf", "viabl", "work", "workabl",
    "compat", "compatibl", "practic", "practicabl", "tenabl", "usabl",
    "reliabl", "availabl", "doabl", "solvabl", "reachabl", "maintainabl",
    "scalabl", "runnabl", "deployabl", "portabl", "operabl", "function",
    "functional", "permit", "afford", "surviv", "sustainabl", "host", "utiliz",
})

_MORPH_CAPABLE_BASES: frozenset[str] = frozenset({
    "achievable", "attainable", "feasible", "possible", "capable", "viable",
    "workable", "tenable", "supported", "compatible", "practical", "practicable",
    "usable", "reliable", "available", "scalable", "maintainable", "sustainable",
    "manageable", "solvable", "doable", "reachable", "runnable", "deployable",
    "functional", "operable", "acceptable", "reasonable", "surmountable",
    "portable", "recoverable", "reversible", "testable", "verifiable",
    "reproducible", "extensible", "stable", "safe", "valid", "consistent",
    "deterministic", "able", "responsive", "trivially", "trivial",
    "deliverable", "buildable", "compilable", "parsable", "parseable", "loadable",
    "read", "readable", "writable", "bearable", "tolerable", "defensible",
    "sufficient", "adequate",
})

_MORPH_NEG_PREFIX_EXCEPTIONS: frozenset[str] = frozenset({
    "unit", "units", "union", "under", "until", "undo", "unless", "unlike",
    "index", "indexed", "input", "inputs", "inner", "install", "inline",
    "into", "inside", "instead", "intend", "intending", "intention", "include",
    "including", "incline", "inclined", "increase", "info", "initial", "init",
    "image", "images", "import", "implement", "impact", "imagine", "immediate",
    "imperative", "imply", "improve", "in-memory", "in-place", "in-process",
})

# Deontic Square Operators
OP_DEONTIC_GAIN: frozenset[str] = frozenset({
    "must", "ought", "mandatory", "required", "non-negotiable", "essential",
    "crucial", "vital", "imperative", "obligatory", "necessary", "compulsory",
    "indispensable", "unavoidable", "needed", "urgent", "critical", "paramount",
    "pressing", "overdue", "priority", "mandated", "requisite",
})

OP_DEONTIC_RELEASE_LEX: frozenset[str] = frozenset({
    "optional", "optionally", "unnecessary", "non-essential", "non-mandatory",
    "nonessential", "nonmandatory", "dispensable", "discretionary", "voluntary",
    "elective", "skippable", "expendable", "superfluous", "unneeded",
    "nice-to-have", "negotiable", "unrequired",
})

OP_DEONTIC_COMMIT: frozenset[str] = frozenset({
    "will", "shall", "definitely", "certainly", "absolutely",
    "surely", "gonna", "committed", "decided",
})

OP_HYPOTHETICAL: frozenset[str] = frozenset({
    "may", "maybe", "perhaps", "possibly", "might", "could", "potentially",
    "probably", "hypothetically", "conceivably", "presumably", "optionally",
    "optional", "imagine", "suppose", "supposing", "consider", "considering",
    "explore", "exploring", "wonder", "wondering", "unclear", "unsure",
    "tentative", "tentatively", "likely", "alternatively", "theoretically",
})

OP_DOUBLE_NEG_BRIDGES: frozenset[str] = frozenset({
    "afford", "risk", "justify", "bear", "tolerate", "stand", "allow",
    "permit", "accept", "excuse", "defend", "dare", "let", "imagine",
    "endure", "stomach", "countenance", "abide",
})

OP_PRIVATIVE_ACTIONS: frozenset[str] = frozenset({
    "fail", "neglect", "skip", "omit", "forget", "ignor", "miss",
    "forgo", "bypass", "abandon", "ceas", "shirk", "overlook",
})

OP_PRIVATIVE_STATE: frozenset[str] = frozenset({
    "lack", "lacks", "lacking", "lacked", "devoid", "bereft", "absent",
    "missing",
})

OP_REFUSE_LEX: frozenset[str] = frozenset({
    "refuse", "refuses", "refused", "refusing", "decline", "declines",
    "declined", "declining", "unwilling", "reluctant", "hesitant", "opposed",
    "loath", "averse", "disinclined", "resistant",
})

OP_VOLITION_PREDS: frozenset[str] = frozenset({
    "inclined", "eager", "keen", "willing", "planning", "intending", "going",
    "gonna", "ready", "prepared", "interested", "enthusiastic", "excited",
    "looking", "aiming", "want", "wants", "wanting", "plan", "plans",
    "intend", "intends", "care", "cares", "bother", "bothering", "tempted",
    "motivated", "persuaded", "convinced", "sold",
})

# Blocker Neutralizers / Causal Preventers (RNA_RIBOSWITCH)
OP_CAUSAL_NEG: frozenset[str] = frozenset({
    "prevent", "avoid", "stop", "mitig", "mitigat", "fix", "solv", "resolv",
    "guard", "protect", "shield", "avert", "preclud", "ward", "elud",
    "bypass", "circumvent", "neutraliz", "elimin", "eliminat", "curb",
    "cur", "halt", "keep", "keeps", "kept", "immun", "free", "bar", "inhibit",
    "deter", "restrain", "sav", "insulat", "isolat", "buffer", "spar", "defend",
})

# CHEMICAL_PH_BUFFERING + DNA_MISMATCH_REPAIR: Conjugate buffer & lesion-excision lexicons
OP_BUFFER_PREVENT_VERBS: frozenset[str] = frozenset({
    "keep", "keeps", "kept", "stop", "stops", "stopped", "prevent", "prevents",
    "prevented", "block", "blocks", "shield", "shields", "protect", "protects",
    "guard", "guards", "sav", "save", "saves", "spar", "spare", "bar", "inhibit",
    "inhibits", "deter", "deters", "preclud", "preclude", "restrain", "restrains",
    "prohibit", "insulat", "insulate", "isolat", "isolate", "buffer", "buffers",
    "avert", "averts", "halt", "halts", "ward", "defend", "immuniz", "neutraliz",
    "mitig", "mitigat",
})

AEC_PERTURBATION_LESIONS: frozenset[str] = AEC_BLOCK | frozenset({
    "meltdown", "cascad", "spiral", "collaps", "outag", "downtim", "spik",
    "flap", "drift", "degrad", "instabil", "failur", "overload", "overrun",
    "underrun", "starvat", "starv", "contention", "livelock", "storm", "flood",
    "avalanch", "backlog", "runaway", "burnout", "brownout", "blackout",
    "breach", "exploit", "glitch", "fault", "error", "except", "flak", "diverg",
    "wedg", "lockup", "backpressur", "stamped", "desync", "balloon", "erod",
    "drain", "burn", "inject", "tamper", "spoof", "corrupt", "bottleneck",
    "deadlock", "oom", "crash", "hang", "freez", "stall", "fail", "break",
    "overflow", "leak", "explod", "chok", "timeout", "thrash", "panic", "segfault",
})

_NON_LESION_GERUNDS: frozenset[str] = frozenset({
    "using", "having", "being", "getting", "making", "doing", "going", "coming",
})

# AMPK Resource Supply-vs-Demand Ratio Lexicon (STC_AMPK_SENSING)
AMPK_SUFFICIENCY: frozenset[str] = frozenset({
    "enough", "sufficient", "adequate", "ample", "plenty", "headroom", "capacity",
})

AMPK_DEFICIT_LEX: frozenset[str] = frozenset({
    "insufficient", "inadequate", "deficient", "underpowered", "undersized",
    "starved", "depleted", "overtaxed", "overcommitted", "underspec", "underspecced",
})

AMPK_SCARCITY_ADJ: frozenset[str] = frozenset({
    "little", "few", "small", "low", "tight", "narrow", "slow", "limited",
    "cramped", "scarce", "tiny", "weak", "underpowered", "constrained", "short",
    "meager", "meagre",
})

AMPK_EXCESS_ADJ: frozenset[str] = frozenset({
    "big", "large", "heavy", "huge", "massive", "expensive", "costly",
    "bulky", "bloated", "high", "steep", "fat", "slow", "hungry",
})

AMPK_EXCEED_VERBS: frozenset[str] = frozenset({
    "exceed", "outstrip", "outgrow", "surpass", "overrun", "exhaust",
    "satur", "saturat", "overwhelm", "overflow", "bust", "breach",
})

AMPK_RESOURCES: frozenset[str] = frozenset({
    "ram", "memory", "mem", "vram", "cpu", "gpu", "tpu", "npu", "disk", "ssd",
    "nvme", "storage", "bandwidth", "throughput", "latency", "heap", "stack",
    "budget", "headroom", "capacity", "ceiling", "cap", "limit", "limits",
    "core", "cores", "thread", "threads", "slot", "slots", "quota", "power",
    "battery", "wattage", "thermal", "space", "room", "tokens", "context",
    "descriptors", "sockets", "connections", "ports", "compute", "iops",
    "cache", "buffer", "swap", "memory-bandwidth", "gpu-ram", "vcpu", "flops",
})

# Analogy & Temporal Retro-Shift Operators
OP_ANALOGY_STRONG: frozenset[str] = frozenset({
    "mirror", "resembl", "similar", "similarly", "akin", "analog", "reminisc",
    "equival", "parallel", "echo", "mimic", "comparabl", "tantamount",
})

OP_ANALOGY_COPULA: frozenset[str] = frozenset({
    "act", "behav", "feel", "felt", "look", "work", "sound", "seem",
    "is", "are", "was", "were", "be", "been", "appear", "oper", "operat",
    "run", "function", "serv", "play", "read",
})

OP_PAST_MARKERS: frozenset[str] = frozenset({
    "previously", "formerly", "before", "once", "old", "older", "legacy",
    "deprecated", "obsolete", "historically", "originally", "earlier",
    "prior", "was", "were", "acted", "behaved", "resembled", "felt",
    "looked", "worked", "sounded", "seemed", "mirrored", "had",
    "operated", "functioned", "ran", "served", "echoed", "mimicked",
    "modeled", "patterned", "antiquated",
})

OP_NEG_TOKENS: frozenset[str] = frozenset({
    "not", "never", "no", "none", "neither", "nor", "without", "hardly",
    "barely", "scarcely",
})

OP_LITOTES_NEG: frozenset[str] = frozenset({
    "not", "never", "hardly", "barely", "scarcely",
})

OP_ADVERB_BRIDGE: frozenset[str] = frozenset({
    "strictly", "necessarily", "really", "always", "truly", "actually",
    "technically", "absolutely", "completely", "totally", "even", "quite",
    "entirely", "all", "that", "very", "so", "too", "just", "merely",
    "purely", "automatically", "inherently", "currently", "particularly",
    "especially", "remotely", "anywhere", "near", "overly", "terribly",
    "super", "speaking", "simply", "way",
})

OP_CAPACITY_VERBS: frozenset[str] = frozenset({
    "fit", "scale", "compile", "boot", "survive", "stay", "hold", "handle",
    "run", "work", "load", "parse", "converge", "finish", "complete", "host",
})

# Third-Party Attribution Subjects & Reporting Verbs (TCELL_TWO_SIGNAL)
ATTR_SUBJECTS: frozenset[str] = frozenset({
    "he", "she", "they", "someone", "somebody", "anyone", "people", "critics",
    "experts", "blog", "post", "article", "paper", "report", "doc", "docs",
    "documentation", "author", "reviewer", "manager", "colleague", "tweet",
    "comment", "thread", "spec", "manual", "guide", "vendor", "analyst",
    "pundit", "journalist", "rumor", "rumour", "source", "sources", "forum",
    "reddit", "hn", "newsletter", "podcast", "study", "survey", "benchmark",
    "whitepaper", "rfc", "stakeholder", "stakeholders", "competitor",
    "competitors", "reviewers", "folks", "engineers", "devs",
    "developers", "users", "management", "leadership", "marketing", "sales",
    "legal", "security", "keynote", "talk", "video", "issue", "ticket",
    "teammate", "coworker", "cto", "ceo", "founder", "client", "customer",
    "boss", "lead", "architect", "maintainer", "commenter", "poster",
    "blogger", "speaker", "consultant", "auditor", "team",
})

ATTR_VERBS: frozenset[str] = frozenset({
    "claim", "argu", "said", "say", "wrot", "writ", "think", "thought",
    "believ", "assert", "stat", "insist", "warn", "report", "suggest",
    "alleg", "maintain", "contend", "told", "mention", "predict", "specul",
    "speculat", "insinu", "insinuat", "remark", "declar", "proclaim",
    "boast", "complain", "tweet", "post", "comment", "opin", "quip",
    "note", "noted", "cit", "quot", "allege", "contended", "claimed",
    "argued", "stated", "asserted", "insisted", "warned", "reported",
    "suggested", "predicted", "complained", "remarked", "believed",
})

_STRICT_REPORT_VERBS: frozenset[str] = frozenset({
    "claimed", "claims", "argued", "argues", "said", "says", "stated", "states",
    "asserted", "asserts", "alleged", "alleges", "insisted", "insists", "warned", "warns",
    "reported", "suggested", "suggests", "contended", "contends", "maintained", "maintains",
    "predicted", "predicts", "speculated", "remarked", "complained", "believed", "believes",
    "thought", "thinks", "wrote", "told", "mentioned", "opined", "tweeted",
})

_NON_SPEAKER_CAPS: frozenset[str] = frozenset({
    "i", "we", "you", "it", "this", "that", "these", "those", "there", "here",
    "let", "let's", "lets", "no", "not", "never", "if", "what", "imagine",
    "suppose", "supposing", "assuming", "maybe", "perhaps", "possibly",
    "actually", "rather", "instead", "although", "though", "while", "whereas",
    "despite", "earlier", "previously", "formerly", "before", "after", "once",
    "drop", "remove", "rip", "forget", "purge", "delete", "axe", "axing",
    "decommissioning", "eliminating", "elimination", "preserving", "adding",
    "rewriting", "running", "streaming", "enabling", "containerizing",
    "plaintext", "our", "my", "your", "the", "a", "an", "some", "all",
    "every", "each", "both", "many", "most", "few", "several", "any",
    "were", "should", "had", "could", "would", "might", "must", "can", "will",
    "under", "sunsetting", "supporting", "syncing",
})

# Stopwords & Low-IDF generic nouns
STOPWORDS: frozenset[str] = frozenset({
    "the", "a", "an", "and", "or", "but", "if", "then", "else", "when",
    "where", "why", "how", "what", "which", "who", "whom", "whose", "that",
    "this", "these", "those", "is", "are", "was", "were", "be", "been",
    "being", "am", "to", "of", "in", "for", "on", "with", "at", "by",
    "from", "as", "into", "through", "during", "before", "after", "above",
    "below", "between", "out", "off", "over", "under", "again", "further",
    "once", "here", "there", "all", "any", "both", "each", "few", "more",
    "most", "other", "some", "such", "no", "nor", "not", "only", "own",
    "same", "so", "than", "too", "very", "just", "also", "now", "ever",
    "still", "already", "actually", "really", "strictly", "necessarily",
    "completely", "easily", "instead", "rather", "however", "yet", "wait",
    "well", "yeah", "yes", "okay", "ok", "sure", "please", "thanks",
    "hello", "hi", "hey", "about", "around", "down", "up", "back",
    "i", "we", "you", "he", "she", "it", "they", "me", "us", "him", "her",
    "them", "my", "our", "your", "his", "its", "their", "mine", "ours",
    "will", "would", "can", "could", "may", "might", "must", "shall",
    "should", "ought", "won't", "can't", "don't", "doesn't", "didn't",
    "isn't", "aren't", "wasn't", "weren't", "haven't", "hasn't", "hadn't",
    "needn't", "mustn't", "shouldn't", "wouldn't", "couldn't", "let's",
    "lets", "we'll", "i'll", "i'd", "we'd", "we're", "i'm", "it's",
    "that's", "there's", "cannot", "never", "maybe", "perhaps", "possibly",
    "have", "has", "had", "do", "does", "did", "get", "got", "make",
    "made", "take", "took", "give", "gave", "go", "going", "gonna", "went",
    "come", "came", "see", "saw", "know", "knew", "think", "thought",
    "use", "used", "using", "need", "needs", "needed", "want", "wants",
    "like", "refuse", "refuses", "drop", "remove", "build", "run", "runs",
    "running", "support", "supports", "rewrite", "rewriting", "touch",
    "impossible", "mandatory", "required", "essential", "non-negotiable",
    "optional", "urgent", "critical", "vital", "able", "capable", "thing",
    "things", "something", "everything", "nothing", "anything", "way",
    "ways", "time", "times", "one", "two", "three", "new", "old", "good",
    "bad", "big", "small", "better", "best", "less", "much", "many",
    "whole", "entire", "single", "plain", "heavy", "stay", "keep", "put",
    "set", "try", "let", "say", "said", "tell", "told", "ask", "asked",
    "feel", "feels", "felt", "act", "acts", "acted", "behave", "behaves",
    "behaved", "resemble", "resembled", "mirror", "mirrors", "fit", "fits",
    "box", "inside", "without", "whenever",
    "introduce", "adding", "add", "swap", "swapped", "switch", "switched",
    "switching", "migrate", "migrated", "deploy", "ship", "forget",
    "prevent", "prevents", "afford", "fail", "failing", "validate",
    "exceed", "exceeds", "zero", "full", "local", "assistant", "gemini",
    "claude", "user", "model", "system", "friday", "monday", "tuesday",
    "wednesday", "thursday", "saturday", "sunday", "today", "tomorrow",
    "yesterday", "week", "month", "year", "right", "scrap", "ditch",
})

LOW_IDF_NOUNS: frozenset[str] = frozenset({
    "part", "step", "name", "type", "value", "case", "point", "idea",
    "first", "second", "next", "last", "current", "default", "general",
    "simple", "basic", "open", "close", "high", "low", "real", "true",
    "false", "note", "info", "detail", "example", "option", "result",
    "state", "mode", "level", "order", "group", "item", "line", "work",
    "help", "need", "stuff", "issue", "problem", "change", "update",
    "version", "question", "answer", "solution", "check", "fact",
    "layer", "file", "code", "data", "text", "list", "user", "page",
})

_CONTRACTIONS: dict[str, tuple[str, ...]] = {
    "can't": ("can", "not"),
    "cannot": ("can", "not"),
    "cant": ("can", "not"),
    "won't": ("won't",),
    "wont": ("won't",),
    "don't": ("do", "not"),
    "doesn't": ("does", "not"),
    "didn't": ("did", "not"),
    "isn't": ("is", "not"),
    "aren't": ("are", "not"),
    "wasn't": ("was", "not"),
    "weren't": ("were", "not"),
    "haven't": ("have", "not"),
    "hasn't": ("has", "not"),
    "hadn't": ("had", "not"),
    "mustn't": ("must", "not"),
    "shouldn't": ("should", "not"),
    "oughtn't": ("ought", "not"),
    "wouldn't": ("would", "not"),
    "couldn't": ("could", "not"),
    "needn't": ("need", "not"),
    "we'll": ("we", "will"),
    "i'll": ("i", "will"),
    "they'll": ("they", "will"),
    "it'll": ("it", "will"),
    "that'll": ("that", "will"),
    "you'll": ("you", "will"),
    "we're": ("we", "are"),
    "i'm": ("i", "am"),
    "they're": ("they", "are"),
    "you're": ("you", "are"),
    "it's": ("it", "is"),
    "that's": ("that", "is"),
    "there's": ("there", "is"),
    "let's": ("let's",),
    "lets": ("let's",),
    "i'd": ("i", "would"),
    "we'd": ("we", "would"),
    "you'd": ("you", "would"),
    "they'd": ("they", "would"),
    "we've": ("we", "have"),
    "i've": ("i", "have"),
}

# CRISPR_PAM_SEED: Union of all exact tokens/stems that can possibly initiate a non-`is` vertex.
# Any clause with zero PAM seed hits AND zero negative-prefix tokens dissociates immediately.
_PAM_TRIGGER_TOKENS: frozenset[str] = (
    OP_DEONTIC_GAIN | OP_DEONTIC_RELEASE_LEX | OP_DEONTIC_COMMIT | OP_HYPOTHETICAL |
    OP_PRIVATIVE_STATE | OP_REFUSE_LEX | OP_NEG_TOKENS | AMPK_SUFFICIENCY |
    AMPK_DEFICIT_LEX | OP_BUFFER_PREVENT_VERBS | OP_ANALOGY_STRONG | frozenset({
        "can", "won't", "let's", "going", "gonna", "have", "has", "need", "needs",
        "want", "wants", "plan", "plans", "planning", "intend", "intends", "like",
        "modeled", "patterned", "rather", "prefer", "if", "were", "had", "would",
        "too", "out", "short", "starved", "strapped", "pass", "passing", "hold",
        "holding", "opt", "opting", "steer", "steering", "punt", "punting",
        "far", "nowhere", "nice", "discretion", "rid", "away", "phase", "phasing",
        "phased", "tear", "tearing", "shut", "shutting", "turn", "turning",
        "wipe", "wiping", "wiped", "are", "am", "from", "unable", "incapable",
        "under",
    })
)

_PAM_TRIGGER_STEMS: frozenset[str] = (
    AEC_REMOVE | AEC_BLOCK | AEC_CAPABLE | OP_CAUSAL_NEG | OP_ANALOGY_STRONG |
    OP_PRIVATIVE_ACTIONS | AMPK_EXCEED_VERBS
)

_AMPK_GATE_TOKENS: frozenset[str] = (
    AMPK_DEFICIT_LEX | frozenset({
        "too", "out", "short", "starved", "strapped", "deprived", "drained",
        "depleted", "enough", "sufficient", "adequate", "ample", "plenty",
    })
)

_PHRASAL_REMOVE_CUES: frozenset[str] = frozenset({"out", "rid", "away", "down", "off"})
_VOLITIONAL_IDIOM_CUES: frozenset[str] = frozenset({
    "pass", "passing", "hold", "holding", "opt", "opting", "steer", "steering",
    "punt", "punting", "sitting", "feel", "mood", "intention", "plans", "desire",
    "interest",
})
_DEONTIC_RELEASE_CUES: frozenset[str] = frozenset({
    "need", "must", "nice", "discretion", "leave", "up",
})
_1P_PROG_COMMIT_WORDS: frozenset[str] = frozenset({
    "going", "using", "keeping", "sticking", "moving", "switching", "shifting",
    "migrating", "adopting", "shipping", "building", "deploying", "rewriting",
    "replacing", "upgrading", "rolling", "pivoting", "transitioning",
    "standardizing", "enforcing", "pinning", "enabling", "integrating",
})

# =============================================================================
# 3. Precompiled Fast Regexes
# =============================================================================
_RE_CODE_FENCE = re.compile(r"```[\s\S]*?```")
_RE_URL = re.compile(r"https?://\S+")
_RE_META_HEADER = re.compile(r"^\[(?:chat|title|topic|session|meta)\b[^\]]*\]\s*$", re.I)
_RE_ASSISTANT_LINE = re.compile(
    r"^(?:\[(?:assistant|model|gemini|claude|system)\]|(?:assistant|model|gemini|claude|system)\s*:)\s*",
    re.I,
)
_RE_USER_LINE = re.compile(
    r"^(?:\[(?:user|human)\]|(?:user|human)\s*:)\s*",
    re.I,
)
_RE_ROLE_PREFIX = re.compile(
    r"^(?:\[(?:user|human|assistant|model|gemini|claude|system)\]|"
    r"(?:user|human|assistant|model|gemini|claude|system)\s*:)\s*",
    re.I,
)
_RE_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'“‘(])|\n+")
_RE_TOKEN = re.compile(r"[a-zA-Z0-9]+(?:['’\-][a-zA-Z0-9]+)*")
_RE_ORIG_TOKEN = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")

# TCELL_TWO_SIGNAL: Assistant offers & third-party attribution
_RE_ASSISTANT_OFFER = re.compile(
    r"\b(?:would\s+you\s+like\s+(?:me\s+)?to|shall\s+i\b|do\s+you\s+want\s+(?:me\s+)?to|"
    r"should\s+i\b|can\s+i\s+(?:help|generate|create|write|make|draft|build|show|assist)|"
    r"may\s+i\b|want\s+me\s+to|let\s+me\s+know\s+if\s+you(?:'d|\s+would)?\s+(?:like|want)|"
    r"would\s+you\s+prefer\s+(?:me\s+)?to|happy\s+to\s+help\s+you|if\s+you\s+would\s+like\s+me\s+to|"
    r"i\s+can\s+also\b)\b",
    re.I,
)

_RE_ACCORDING_TO = re.compile(
    r"(?:^\s*|\b)(?:according\s+to\b|per\s+the\s+(?:blog|post|article|rfc|spec|report|docs?|paper|comment|thread)\b|"
    r"rumou?r\s+has\s+it\b|word\s+(?:is|has\s+it)\b|supposedly\b|allegedly\b)",
    re.I,
)

_RE_LEADING_HYP = re.compile(
    r"^\s*(?:what\s+if\b|imagine\s+if\b|imagine\b|suppose\b|supposing\b|assuming\b|"
    r"hypothetically\b|theoretically\b|in\s+theory\b|let's\s+say\b|"
    r"were\s+(?:we|i|you|they|it)\s+to\b|were\s+(?:we|it)\b|"
    r"should\s+(?:we|they|it)\s+(?:ever\s+)?(?:decide|switch|migrate|move|adopt|choose|try|need)\b|"
    r"had\s+(?:we|they|it|i|you)\s+[a-z]+(?:ed|en|t|wn)\b)",
    re.I,
)

_RE_IF_COUNTERFACTUAL = re.compile(
    r"^\s*(?:even\s+)?if\b.+\b(?:would|could|might)\b|"
    r"^\s*(?:even\s+)?if\s+(?:we|i|you|they|it)\s+(?:ever|were|had|"
    r"switched|migrated|moved|replaced|dropped|used|tried|adopted|went|changed|rewrote)\b",
    re.I,
)

# RNA_RIBOSWITCH: Leading Contrast/Concessive Cleavage & Mid-Sentence Pivots
_RE_LEADING_CONCESSIVE = re.compile(
    r"^\s*(?:rather\s+than|instead\s+of|although|though|even\s+though|while|whereas|despite|in\s+spite\s+of)\s+"
    r"([^,]+),\s*(.+)$",
    re.I,
)

_RE_CLAUSE_PIVOT = re.compile(
    r"\s*(?:;|\u2014|\u2013|--|\s-\s|,\s+(?:but|yet|however|whereas|instead|so|therefore|thus)\b|"
    r"\bbut\s+now\b|\binstead,)\s*",
    re.I,
)

_RE_PIVOT_CUE = re.compile(r"^(?:instead|alternatively|rather|however|but\s+now)\b", re.I)
_RE_LEADING_CORRECTION = re.compile(
    r"^\s*(not\s+what\s+i\s+meant|no|nope|wait|actually|sorry|never\s+mind|scratch\s+that),\s*(.+)$",
    re.I,
)
_RE_COORD_PROHIBIT = re.compile(r"(?:,\s*|\s+)and\s+(?=(?:never|do\s+not|don't)\b)", re.I)
_RE_UI_CHROME_LINE = re.compile(
    r"^(?:you\s+stopped\s+this\s+response|show\s+thinking|hide\s+thinking|chatgpt|"
    r"ran\s+\d+\s+commands?.*|viewed\s+\d+\s+files?.*|download\s+\S+|"
    r"\[\[canvas:[^\]]+\]\]|[A-Za-z0-9_.-]+\.md)$",
    re.I,
)

_RE_VOLITIONAL_IDIOM = re.compile(
    r"\b(?:passing\s+on|pass\s+on|holding\s+off|hold\s+off|opting\s+out|opt\s+out|"
    r"steering\s+clear|steer\s+clear|punting\s+on|punt\s+on|sitting\s+(?:this|that)\s+out|"
    r"don't\s+feel\s+like|do\s+not\s+feel\s+like|not\s+in\s+the\s+mood\s+to|"
    r"no\s+(?:intention|plans|desire|interest)\s+(?:to|of|in))\b",
    re.I,
)

_RE_DEONTIC_RELEASE_IDIOM = re.compile(
    r"\b(?:no\s+need\s+to|not\s+a\s+must|isn't\s+a\s+must|is\s+not\s+a\s+must|"
    r"nice\s+to\s+have|up\s+to\s+you|at\s+your\s+discretion|take\s+it\s+or\s+leave\s+it)\b",
    re.I,
)

_RE_FAR_FROM = re.compile(
    r"\b(?:far\s+from|nowhere\s+near|by\s+no\s+means|not\s+at\s+all)\b",
    re.I,
)

_RE_PHRASAL_REMOVE = re.compile(
    r"\b(?:phas(?:e|es|ed|ing)\s+out|get(?:ting|s)?\s+rid\s+of|do(?:ing|es)?\s+away\s+with|"
    r"tear(?:ing|s)?\s+down|cut(?:ting|s)?\s+out|wind(?:ing|s)?\s+down|"
    r"shut(?:ting|s)?\s+down|turn(?:ing|s)?\s+off|switch(?:ing|es)?\s+off|"
    r"kill(?:ing|s)?\s+off|clear(?:ing|s)?\s+out|weed(?:ing|s)?\s+out|"
    r"root(?:ing|s)?\s+out|stamp(?:ing|s)?\s+out|wip(?:e|es|ed|ing)\s+out|"
    r"(?:mov|migrat|switch|stepp?)(?:e|es|ed|ing)?\s+(?:away\s+from|off\s+of))\b",
    re.I,
)

_RE_STRONG_PROHIBITION = re.compile(
    r"\b(?:under\s+no\s+circumstances|in\s+no\s+case|on\s+no\s+account|at\s+no\s+point|never\s+under\s+any)\b",
    re.I,
)

# =============================================================================
# 4. Memoized Stemmer, Morphological Negation Analyzer & Target Extractor
# =============================================================================
@lru_cache(maxsize=4096)
def _stem(word: str) -> str:
    """Fast deterministic morphological normalizer for AEC invariant collapse."""
    w = word.lower()
    if len(w) <= 3:
        return w
    if w in ("ooms", "ooming", "oomed"):
        return "oom"
    if w in ("axing", "axed", "axes"):
        return "axe"
    if w.endswith("ation") and len(w) > 6:
        return w[:-5]
    if w.endswith("tion") and len(w) > 5:
        return w[:-4]
    if w.endswith("ing") and len(w) > 5:
        base = w[:-3]
        if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "lsz":
            base = base[:-1]
        return base
    if w.endswith("ied") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("ed") and len(w) > 4:
        base = w[:-2]
        if len(base) >= 3 and base[-1] == base[-2] and base[-1] not in "lsz":
            base = base[:-1]
        return base
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("es") and len(w) > 4 and w[-3] in "sxzho":
        return w[:-2]
    if w.endswith("s") and len(w) > 3 and not w.endswith(("ss", "us", "is", "os")):
        w = w[:-1]
    elif w.endswith("ly") and len(w) > 5:
        w = w[:-2]
    if w.endswith("e") and len(w) > 4 and not w.endswith(("ee", "ye", "oe")):
        return w[:-1]
    return w


@lru_cache(maxsize=4096)
def _classify_morph_neg(word: str) -> str | None:
    """Compositional morphological prefix analyzer (un-/in-/im-/ir-/il-/non-)."""
    w = word.lower()
    if len(w) < 5 or w in _MORPH_NEG_PREFIX_EXCEPTIONS:
        return None
    if w == "non-negotiable":
        return "DEONTIC_GAIN"
    if w in OP_DEONTIC_RELEASE_LEX:
        return "NEG_DEONTIC_LEX"

    if w.startswith("non-"):
        base = w[4:]
    elif w.startswith("non") and len(w) >= 7:
        base = w[3:]
    elif w.startswith(("un", "in", "im", "ir", "il")) and len(w) >= 6:
        base = w[2:]
    else:
        return None

    if len(base) < 4:
        return None
    if base in ("necessary", "essential", "mandatory", "required", "obligatory", "compulsory"):
        return "NEG_DEONTIC_LEX"
    if base in _MORPH_CAPABLE_BASES:
        return "NEG_CAPABLE"
    if base.endswith(("able", "ible")) and len(base) >= 6:
        root = _stem(base[:-4])
        if root in AEC_CAPABLE or root in AEC_COMMIT or base in _MORPH_CAPABLE_BASES or len(base) >= 7:
            return "NEG_CAPABLE"
    if _stem(base) in AEC_CAPABLE:
        return "NEG_CAPABLE"
    return None


@lru_cache(maxsize=4096)
def _norm_target(word: str) -> str:
    w = word.lower().strip("'-")
    if len(w) <= 2:
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("s") and len(w) > 3 and not w.endswith(("ss", "us", "is", "os", "ms", "js", "ts", "rs")):
        return w[:-1]
    return w


def _tokenize_and_raw(clean_low: str) -> tuple[list[str], list[str]]:
    """Single-pass tokenization returning (expanded_tokens, raw_tokens)."""
    raw = _RE_TOKEN.findall(clean_low)
    out: list[str] = []
    for tok in raw:
        exp = _CONTRACTIONS.get(tok)
        if exp is not None:
            out.extend(exp)
        else:
            out.append(tok)
    return out, raw


def _extract_targets_from_raw(raw_tokens: list[str]) -> list[str]:
    """Extract high-specificity domain/namespace targets from already-tokenized raw tokens."""
    seen: set[str] = set()
    targets: list[str] = []
    for tok in raw_tokens:
        if tok in STOPWORDS or len(tok) < 2 or tok.isdigit() or "'" in tok:
            continue
        nt = _norm_target(tok)
        if nt in STOPWORDS or len(nt) < 2:
            continue
        if nt not in seen:
            seen.add(nt)
            targets.append(nt)
    return targets


def _token_specificity(tok: str) -> float:
    if tok in LOW_IDF_NOUNS:
        return 0.45
    w = 1.0
    if any(ch.isdigit() for ch in tok) or "-" in tok or "_" in tok or "+" in tok:
        w += 0.45
    if len(tok) >= 7:
        w += 0.25
    elif len(tok) <= 3:
        w -= 0.15
    return max(0.45, w)


def _pack_result(
    text: str,
    vertex: str,
    magnitude: float,
    targets: list[str],
    quarantined: bool = False,
    pivot_cue: bool = False,
) -> dict[str, Any]:
    vx, vy, vr = VERTEX_COORDS[vertex]
    if vertex == "is" or magnitude <= 0.0:
        return {
            "text": text,
            "vertex": "is",
            "x": 0.0,
            "y": 0.0,
            "r": 0.0,
            "coords": {"x": 0.0, "y": 0.0, "r": 0.0},
            "magnitude": 0.0,
            "targets": targets,
            "quarantined": quarantined,
            "pivot_cue": pivot_cue,
        }
    cx = round(vx * magnitude, 4)
    cy = round(vy * magnitude, 4)
    cr = round(vr * magnitude, 4)
    return {
        "text": text,
        "vertex": vertex,
        "x": cx,
        "y": cy,
        "r": cr,
        "coords": {"x": cx, "y": cy, "r": cr},
        "magnitude": round(magnitude, 4),
        "targets": targets,
        "quarantined": quarantined,
        "pivot_cue": pivot_cue,
    }


# =============================================================================
# 5. CRISPR_PAM_SEED & TCELL_TWO_SIGNAL Proofreading Gates
# =============================================================================
def _has_pam_seed(tokens: list[str], stems: list[str]) -> bool:
    """
    CRISPR_PAM_SEED: Fast O(L) high-specificity PAM pre-key check.
    Returns True iff at least one token/stem can initiate a non-`is` modal/AEC/AMPK/analogy fold.
    """
    for tok, st in zip(tokens, stems):
        if tok in _PAM_TRIGGER_TOKENS or st in _PAM_TRIGGER_STEMS:
            return True
        if len(tok) >= 6 and tok[:2] in ("un", "in", "im", "ir", "il"):
            return True
        if len(tok) >= 7 and tok.startswith("non"):
            return True
    return False


def _is_third_party_attributed(
    clean_orig: str,
    clean_low: str,
    tokens: list[str],
    stems: list[str],
) -> bool:
    """
    TCELL_TWO_SIGNAL: Detect leading or trailing third-party reported speech (anergy gate).
    Fast-exits immediately if neither `according/per/rumor` nor any reporting verb is present.
    """
    if (
        "according " in clean_low
        or "per the " in clean_low
        or "rumor" in clean_low
        or "rumour" in clean_low
        or "supposedly" in clean_low
        or "allegedly" in clean_low
    ):
        if _RE_ACCORDING_TO.search(clean_orig):
            return True

    n = len(tokens)
    if n < 3:
        return False

    # Fast proofreading gate: must contain at least one reporting verb
    has_attr_verb = False
    for tok, st in zip(tokens, stems):
        if tok in ATTR_VERBS or st in ATTR_VERBS:
            has_attr_verb = True
            break
    if not has_attr_verb:
        return False

    # Leading third-party subjects in window [0..6]
    limit = min(n, 7)
    subj_idx = -1
    for i in range(limit - 1):
        if tokens[i] in ATTR_SUBJECTS or stems[i] in ATTR_SUBJECTS:
            subj_idx = i
            break
    if subj_idx != -1:
        for j in range(subj_idx + 1, min(n, subj_idx + 5)):
            if tokens[j] in ATTR_VERBS or stems[j] in ATTR_VERBS:
                return True

    # Trailing attribution ("..., he claimed" / "..., the reviewer warned")
    if "," in clean_orig and n >= 5:
        tail_start = max(0, n - 5)
        for i in range(tail_start, n - 1):
            if tokens[i] in ATTR_SUBJECTS or stems[i] in ATTR_SUBJECTS:
                for j in range(i + 1, min(n, i + 3)):
                    if tokens[j] in _STRICT_REPORT_VERBS:
                        return True

    # Structural Determiner/Possessive + NP + strict reporting verb
    if tokens[0] in ("my", "our", "their", "his", "her", "the", "a", "an", "some", "that", "this"):
        for j in range(2, min(n, 5)):
            if tokens[j - 1] in ("in", "on", "under", "for", "with", "from", "to", "of", "at", "by"):
                break
            if tokens[j] in _STRICT_REPORT_VERBS:
                return True

    # Capitalized proper-noun speaker + reporting verb
    orig_toks = _RE_ORIG_TOKEN.findall(clean_orig)
    if len(orig_toks) >= 3:
        first_low = orig_toks[0].lower()
        _fp_and_adv = (
            "i", "i'm", "i'll", "i'd", "i've", "we", "we're", "we'll", "we'd", "we've",
            "you", "let's", "lets", "honestly", "frankly", "actually", "personally",
            "realistically", "truthfully", "clearly", "obviously", "fortunately",
        )
        if first_low not in _fp_and_adv:
            has_named_subj = False
            cap_end = 0
            for idx in range(min(4, len(orig_toks) - 1)):
                ot = orig_toks[idx]
                ol = ot.lower()
                if ol in _fp_and_adv:
                    break
                if ot[0].isupper() and ol not in _NON_SPEAKER_CAPS and not ot.isupper():
                    has_named_subj = True
                    cap_end = idx
                elif has_named_subj:
                    break
            if has_named_subj:
                for j in range(cap_end + 1, min(len(orig_toks), cap_end + 4)):
                    oj = orig_toks[j].lower()
                    if j > 0 and orig_toks[j - 1].lower() == "to":
                        continue
                    if oj in ATTR_VERBS or _stem(oj) in ATTR_VERBS:
                        return True
    return False


def _is_counterfactual_conditional(clean_orig: str, clean_low: str) -> bool:
    """Fast-gated counterfactual & hypothetical conditional membrane."""
    first = clean_low.lstrip()[:12]
    if not first.startswith((
        "if ", "even if ", "what if", "imagine", "suppos", "assuming",
        "hypothet", "theoret", "in theory", "let's say", "were ", "should ", "had ",
    )):
        return False
    return bool(_RE_LEADING_HYP.match(clean_orig) or _RE_IF_COUNTERFACTUAL.match(clean_orig))


# =============================================================================
# 6. Compositional Operator Checks (RNA_RIBOSWITCH + STC_AMPK_SENSING)
# =============================================================================
def _check_double_negation(
    clean_low: str,
    tokens: list[str],
    stems: list[str],
    morph_tags: list[str | None],
) -> str | None:
    n = len(tokens)
    has_far_from = (
        ("far " in clean_low or "nowhere " in clean_low or "means" in clean_low or "at all" in clean_low)
        and bool(_RE_FAR_FROM.search(clean_low))
    )

    if has_far_from:
        for j in range(n):
            if morph_tags[j] == "NEG_CAPABLE" or stems[j] in (
                "imposs", "impossibl", "infeas", "infeasibl", "unviabl",
                "unworkabl", "unabl", "unachiev", "unachievabl", "unattain", "unattainabl",
            ):
                return "can_be"
            if morph_tags[j] == "NEG_DEONTIC_LEX" or tokens[j] in OP_DEONTIC_RELEASE_LEX:
                return "will_be"

    for i, tok in enumerate(tokens):
        if tok not in OP_LITOTES_NEG and tok != "won't":
            continue
        for j in range(i + 1, min(n, i + 7)):
            tj = tokens[j]
            sj = stems[j]
            mj = morph_tags[j]

            if tj in OP_DOUBLE_NEG_BRIDGES or sj in OP_DOUBLE_NEG_BRIDGES:
                for k in range(j + 1, min(n, j + 5)):
                    tk = tokens[k]
                    sk = stems[k]
                    if tk == "not" or tk in OP_PRIVATIVE_ACTIONS or sk in OP_PRIVATIVE_ACTIONS:
                        return "will_be"

            if tj in OP_PRIVATIVE_ACTIONS or sj in OP_PRIVATIVE_ACTIONS:
                if tok == "won't" or (i > 0 and tokens[i - 1] in ("does", "did", "will")):
                    return "can_be"
                return "will_be"

            if mj == "NEG_DEONTIC_LEX" or tj in OP_DEONTIC_RELEASE_LEX:
                return "will_be"

            if (
                mj == "NEG_CAPABLE"
                or tj in ("impossible", "unable", "infeasible", "unviable", "unworkable", "incapable", "unachievable", "unattainable")
                or sj in ("imposs", "impossibl", "unabl", "infeas", "infeasibl", "unachiev", "unachievabl", "unattain", "unattainabl")
            ):
                return "can_be"

            if tj in OP_PRIVATIVE_STATE or sj == "lack":
                return "can_be"

            if tj == "not" and j > i + 1 and tokens[j - 1] not in ("and", "or", "but"):
                return "will_be"

            if tj in ("but", "yet", "however", "because", "although", "while"):
                break
    return None


def _has_negated_deontic_release(
    clean_low: str,
    tokens: list[str],
    token_set: set[str],
    morph_tags: list[str | None],
) -> bool:
    if not token_set.isdisjoint(_DEONTIC_RELEASE_CUES) and _RE_DEONTIC_RELEASE_IDIOM.search(clean_low):
        return True

    for tok, mt in zip(tokens, morph_tags):
        if mt == "NEG_DEONTIC_LEX" or tok in OP_DEONTIC_RELEASE_LEX:
            return True

    n = len(tokens)
    for i, tok in enumerate(tokens):
        if tok not in ("not", "never", "hardly", "scarcely", "barely"):
            continue
        if i > 0 and tokens[i - 1] in ("must", "shall", "should", "ought"):
            continue
        if i > 0 and tokens[i - 1] == "need":
            return True
        j = i + 1
        steps = 0
        while j < n and steps < 4:
            tj = tokens[j]
            if tj in OP_DEONTIC_GAIN:
                return True
            if tj in ("have", "has", "need", "needs") and j + 1 < n and tokens[j + 1] == "to":
                return True
            if tj in OP_ADVERB_BRIDGE or tj in ("be", "been", "being"):
                j += 1
                steps += 1
                continue
            break
    return False


def _has_deontic_prohibition(clean_low: str, tokens: list[str]) -> bool:
    if "no " in clean_low and _RE_STRONG_PROHIBITION.search(clean_low):
        return True
    n = len(tokens)
    for i in range(n - 1):
        if tokens[i] in ("must", "shall", "should", "ought") and tokens[i + 1] in ("not", "never"):
            return True
    return False


def _check_mmr_ph_buffer(
    tokens: list[str],
    stems: list[str],
    has_can_neg: bool,
) -> str | None:
    """
    DNA_MISMATCH_REPAIR + CHEMICAL_PH_BUFFERING (Unified Single-Pass Gate):
      Analyzes `<BUFFER/PREVENT_VERB> <NP (1..9 tokens)> (from|against) <target>`:
        - CHEMICAL_PH_BUFFERING: Perturbation/lesion complement (`AEC_PERTURBATION_LESIONS`)
          is neutralized into `can_be`; negated buffer inverts to `cant_be`.
        - DNA_MISMATCH_REPAIR: Positive capability/commitment complement (`AEC_CAPABLE` /
          `AEC_COMMIT`) is functional inhibition (`cant_be`); negated inverts to `can_be`.
          Unknown gerunds (`-ing`) discriminate 1st-person objects (`us`/`me`/`you`/`team`/
          `users` -> functional inhibition) vs. system objects (-> lesion excision).
    """
    n = len(tokens)
    for i in range(n - 2):
        if tokens[i] not in OP_BUFFER_PREVENT_VERBS and stems[i] not in OP_BUFFER_PREVENT_VERBS:
            continue
        outer_neg = has_can_neg
        if not outer_neg:
            for b in range(max(0, i - 3), i):
                if tokens[b] in ("not", "never", "won't", "hardly", "barely", "scarcely"):
                    outer_neg = True
                    break

        prep_idx = -1
        for j in range(i + 1, min(n - 1, i + 10)):
            if tokens[j] in ("from", "against"):
                prep_idx = j
                break
        if prep_idx == -1:
            continue

        rhs_has_lesion = False
        rhs_has_pos = False
        first_tok = tokens[prep_idx + 1]
        first_stem = stems[prep_idx + 1]
        for k in range(prep_idx + 1, min(n, prep_idx + 7)):
            tk = tokens[k]
            sk = stems[k]
            if sk in AEC_PERTURBATION_LESIONS or tk in AEC_PERTURBATION_LESIONS:
                rhs_has_lesion = True
                break
        if not rhs_has_lesion:
            if first_stem in AEC_COMMIT or first_stem in AEC_CAPABLE or first_tok in AEC_CAPABLE:
                rhs_has_pos = True
            elif tokens[prep_idx] == "against":
                # Shielding/guarding/protecting <NP> against <threat> is inherently protective buffering
                rhs_has_lesion = True
            else:
                has_rhs_gerund = any(
                    tokens[k].endswith("ing") and len(tokens[k]) > 5 and tokens[k] not in _NON_LESION_GERUNDS
                    for k in range(prep_idx + 1, min(n, prep_idx + 5))
                )
                if has_rhs_gerund:
                    obj_is_1p = any(
                        tokens[m] in ("us", "me", "you", "team", "users")
                        for m in range(i + 1, prep_idx)
                    )
                    if obj_is_1p:
                        rhs_has_pos = True
                    else:
                        rhs_has_lesion = True

        if rhs_has_lesion:
            return "cant_be" if outer_neg else "can_be"
        if rhs_has_pos:
            return "can_be" if outer_neg else "cant_be"
    return None


def _check_ampk_resource_ratio(
    tokens: list[str],
    stems: list[str],
    token_set: set[str],
) -> str | None:
    """
    STC_AMPK_SENSING (AMPK Supply-vs-Demand Ratio Checkpoint):
      Detects cooperative resource insufficiency -> `cant_be` (and litotes/negated
      excess -> `can_be`):
        1. Lexical deficit: `insufficient/inadequate/underpowered/starved/depleted/...`
        2. Negated sufficiency: `(not|never|hardly|barely|scarcely|no|without|lack*) + [0..4] + (enough|sufficient|adequate)`
        3. Depleted supply: `(out of | short on/of | starved of/for | strapped for | depleted of) + <resource>`
        4. Scarcity/Excess ratio: `too + <scarcity/excess_adj/much/many> + (<resource>|to|for)`
        5. Demand-exceeds-supply: `(exceed|outstrip|surpass|exhaust|saturat|overrun|overflow) + <resource>`
    """
    tokens = [t.lower().strip(".,;:!?\"'()[]{}") for t in tokens]
    stems = [s.lower().strip(".,;:!?\"'()[]{}") for s in stems]
    token_set = set(tokens)
    n = len(tokens)

    # 1. Explicit lexical deficit ("insufficient RAM", "underpowered for 13B")
    if not token_set.isdisjoint(AMPK_DEFICIT_LEX):
        for i, tok in enumerate(tokens):
            if tok in AMPK_DEFICIT_LEX:
                neg_before = any(tokens[b] in ("not", "never", "hardly") for b in range(max(0, i - 3), i))
                return "can_be" if neg_before else "cant_be"

    # 2. Sufficiency ratio ("doesn't have enough RAM" -> cant_be; "has enough bandwidth to stream" -> can_be)
    if not token_set.isdisjoint(AMPK_SUFFICIENCY):
        for i, tok in enumerate(tokens):
            if tok in ("enough", "sufficient", "adequate", "ample", "plenty"):
                neg_before = False
                for b in range(max(0, i - 5), i):
                    tb = tokens[b]
                    if tb in ("but", "yet", "however", "because"):
                        neg_before = False
                    elif tb in ("not", "never", "hardly", "barely", "scarcely", "no", "without", "lack", "lacks", "lacking", "lacked", "missing", "devoid"):
                        neg_before = True
                if neg_before:
                    return "cant_be"
                # Positive verified sufficiency when paired with a resource noun + action/purpose cue
                has_res_after = any(tokens[f] in AMPK_RESOURCES for f in range(i + 1, min(n, i + 4)))
                has_purpose = any(tokens[f] in ("to", "for") for f in range(i + 1, min(n, i + 5)))
                if has_res_after and has_purpose:
                    return "can_be"

    # 3. Depleted supply ("out of RAM", "short on memory", "starved of CPU")
    for i in range(n - 1):
        ti = tokens[i]
        if ti == "out" and tokens[i + 1] == "of" and i + 2 < n:
            if tokens[i + 2] in AMPK_RESOURCES or (i + 3 < n and tokens[i + 3] in AMPK_RESOURCES):
                return "cant_be"
        elif ti in ("short", "starved", "strapped", "deprived", "drained", "depleted") and tokens[i + 1] in ("on", "of", "for"):
            return "cant_be"

    # 4. `too <scarcity/excess_adj>` ratio check
    if "too" in token_set:
        for i in range(n - 1):
            if tokens[i] != "too":
                continue
            nxt = tokens[i + 1]
            if i > 0 and tokens[i - 1] in ("not", "never"):
                continue
            if nxt in AMPK_SCARCITY_ADJ:
                for k in range(i + 2, min(n, i + 5)):
                    if tokens[k] in AMPK_RESOURCES or tokens[k] == "to":
                        return "cant_be"
            elif nxt in AMPK_EXCESS_ADJ:
                if i + 2 < n and (tokens[i + 2] in ("to", "for") or tokens[i + 2] in AMPK_RESOURCES):
                    return "cant_be"
            elif nxt in ("much", "many"):
                for k in range(i + 2, min(n, i + 5)):
                    if tokens[k] in AMPK_RESOURCES:
                        return "cant_be"

    # 5. Demand-exceeds-supply verbs + resource ("exceeds our memory ceiling", "exhausts disk IOPS")
    if not token_set.isdisjoint(AMPK_RESOURCES):
        for i, st in enumerate(stems):
            if st in AMPK_EXCEED_VERBS or tokens[i] in AMPK_EXCEED_VERBS:
                neg_before = any(tokens[b] in ("not", "never", "won't") for b in range(max(0, i - 3), i))
                for f in range(i + 1, min(n, i + 6)):
                    if tokens[f] in AMPK_RESOURCES:
                        return "can_be" if neg_before else "cant_be"

    return None


def _has_privative_blocker(tokens: list[str], stems: list[str]) -> bool:
    n = len(tokens)
    for i, (tok, st) in enumerate(zip(tokens, stems)):
        if tok in ("lack", "lacks", "lacking", "lacked", "devoid", "bereft"):
            return True
        if st == "fail" and i + 1 < n and tokens[i + 1] == "to":
            return True
        if tok in ("unable", "incapable"):
            return True
        if tok in ("missing", "without", "no") and i + 1 < n:
            nxt = tokens[i + 1]
            nxt_st = stems[i + 1]
            if nxt in ("support", "capability", "compatibility", "access", "ability") or nxt_st in ("support", "capabl", "compat"):
                return True
    return False


def _has_negated_capable(tokens: list[str], stems: list[str]) -> bool:
    n = len(tokens)
    for i, tok in enumerate(tokens):
        if tok not in ("not", "never"):
            continue
        for j in range(i + 1, min(n, i + 4)):
            if stems[j] in AEC_CAPABLE or tokens[j] in AEC_CAPABLE:
                return True
    return False


def _has_analogy(tokens: list[str], stems: list[str]) -> bool:
    n = len(tokens)
    for i, (tok, st) in enumerate(zip(tokens, stems)):
        if st in OP_ANALOGY_STRONG or tok in OP_ANALOGY_STRONG:
            return True
        if tok in ("modeled", "patterned") and i + 1 < n and tokens[i + 1] in ("after", "on"):
            return True
        if tok == "like":
            if i + 1 < n and tokens[i + 1] == "to":
                continue
            prev = tokens[i - 1] if i > 0 else ""
            prev_st = stems[i - 1] if i > 0 else ""
            if prev in ("would", "i", "we", "you", "they", "really", "also", "feel"):
                if prev != "feel":
                    continue
            if prev in OP_ANALOGY_COPULA or prev_st in OP_ANALOGY_COPULA:
                return True
            if i + 1 < n and tokens[i + 1] in ("a", "an", "the"):
                return True
            if prev in ("more", "just", "something", "much", "quite", "almost", "kind", "sort"):
                return True
    return False


def _has_past_frame(tokens: list[str]) -> bool:
    n = len(tokens)
    for i, tok in enumerate(tokens):
        if tok in OP_PAST_MARKERS:
            return True
        if tok == "used" and i + 1 < n and tokens[i + 1] == "to":
            return True
        if tok == "back" and i + 1 < n and tokens[i + 1] in ("when", "then", "in"):
            return True
    return False


def _has_volitional_refusal(clean_low: str, tokens: list[str], token_set: set[str]) -> bool:
    if not token_set.isdisjoint(_VOLITIONAL_IDIOM_CUES) and _RE_VOLITIONAL_IDIOM.search(clean_low):
        return True
    n = len(tokens)
    for i, tok in enumerate(tokens):
        if tok in OP_REFUSE_LEX:
            return True
        if tok in ("rather", "prefer") and i + 1 < n and tokens[i + 1] == "not":
            return True
        if tok in ("not", "hardly", "scarcely", "barely"):
            if i > 0 and tokens[i - 1] in ("must", "shall", "should", "ought"):
                continue
            j = i + 1
            steps = 0
            while j < n and steps < 3:
                tj = tokens[j]
                if tj in OP_VOLITION_PREDS:
                    return True
                if tj in OP_ADVERB_BRIDGE:
                    j += 1
                    steps += 1
                    continue
                break
    return False


def _has_1p_progressive_commitment(tokens: list[str], stems: list[str]) -> str | None:
    n = len(tokens)
    for i in range(n - 2):
        if tokens[i] in ("we", "i") and tokens[i + 1] in ("are", "am"):
            negated = False
            j = i + 2
            while j < min(n, i + 5):
                tj = tokens[j]
                if tj == "not":
                    negated = True
                    j += 1
                    continue
                if tj in OP_ADVERB_BRIDGE or tj in ("now", "currently", "officially", "actively", "already", "finally"):
                    j += 1
                    continue
                if tj.endswith("ing") and len(tj) > 4:
                    st = stems[j]
                    if tj in OP_HYPOTHETICAL or st in ("consider", "explor", "wonder", "think", "evaluat", "weigh"):
                        return "may_be"
                    if negated:
                        return "wont_be"
                    if st in AEC_REMOVE or tj in AEC_REMOVE or st in ("avoid", "reject", "shun", "eschew"):
                        return "is_not"
                    if st in ("skip", "defer", "punt"):
                        return "wont_be"
                    if st in AEC_COMMIT or tj in AEC_COMMIT or tj in _1P_PROG_COMMIT_WORDS:
                        return "will_be"
                break
    return None


def _is_wont_physical_capacity(tokens: list[str], stems: list[str]) -> bool:
    n = len(tokens)
    for i, tok in enumerate(tokens):
        if tok == "won't" or (tok == "will" and i + 1 < n and tokens[i + 1] == "not"):
            start = i + 1 if tok == "won't" else i + 2
            for j in range(start, min(n, start + 3)):
                if tokens[j] in OP_CAPACITY_VERBS or stems[j] in OP_CAPACITY_VERBS:
                    return True
    return False


# =============================================================================
# 7. Core Proofread Cascade on an Atomic Clause
# =============================================================================
def _quick_offer_check(clean: str, clean_low: str) -> bool:
    """Fast pre-gated offer check before invoking _RE_ASSISTANT_OFFER."""
    if (
        "?" in clean
        or "you " in clean_low
        or " i " in clean_low
        or clean_low.startswith(("shall ", "should ", "can i", "may i", "would you", "want me", "let me", "happy to", "if you", "i can also"))
    ):
        return bool(_RE_ASSISTANT_OFFER.search(clean))
    return False


def _evaluate_atomic_clause(
    clean: str,
    role: str = "user",
    extract_targets_on_is: bool = True,
    pre_tokens: tuple[list[str], list[str], list[str], str] | None = None,
) -> dict[str, Any]:
    """
    Evaluate a single atomic clause via KINETIC_PROOFREADING checkpoints:
      CP0: Empty / Offer / Assistant-Question anergy
      CP1: Single-pass tokenization + CRISPR_PAM_SEED dissociation gate
      CP2: TCELL_TWO_SIGNAL attribution & counterfactual membrane
      CP3: Single O(L) feature scan + flag-gated compositional algebra
    """
    if not clean:
        return _pack_result("", "is", 0.0, [], quarantined=True)

    clean_low = pre_tokens[3] if pre_tokens is not None else clean.lower().replace("’", "'")
    pivot_cue = clean_low.startswith(("instead", "alternatively", "rather", "however", "but now"))

    # --- CP0: TCELL_TWO_SIGNAL Assistant Offer / Question Anergy ---
    if _quick_offer_check(clean, clean_low):
        return _pack_result(clean, "is", 0.0, [], quarantined=True, pivot_cue=pivot_cue)
    if role == "assistant" and clean.endswith("?"):
        return _pack_result(clean, "is", 0.0, [], quarantined=True, pivot_cue=pivot_cue)

    # --- CP1: Single-Pass Tokenization + CRISPR_PAM_SEED Gate ---
    if pre_tokens is not None:
        tokens, raw_tokens, stems, _ = pre_tokens
    else:
        tokens, raw_tokens = _tokenize_and_raw(clean_low)
        if not tokens:
            return _pack_result(clean, "is", 0.0, [], quarantined=True, pivot_cue=pivot_cue)
        stems = [_stem(t) for t in tokens]

    if not _has_pam_seed(tokens, stems):
        targets = _extract_targets_from_raw(raw_tokens) if extract_targets_on_is else []
        return _pack_result(clean, "is", 0.0, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP2: TCELL_TWO_SIGNAL Attribution & Counterfactual Membrane ---
    if _is_third_party_attributed(clean, clean_low, tokens, stems):
        targets = _extract_targets_from_raw(raw_tokens) if extract_targets_on_is else []
        return _pack_result(clean, "is", 0.0, targets, quarantined=True, pivot_cue=pivot_cue)

    targets = _extract_targets_from_raw(raw_tokens)

    if _is_counterfactual_conditional(clean, clean_low):
        return _pack_result(clean, "may_be", 0.80, targets, quarantined=False, pivot_cue=pivot_cue)

    morph_tags = [_classify_morph_neg(t) for t in tokens]
    token_set = set(tokens)

    # --- CP3a: Double Negation Orthogonal Involution (M^2 = I) ---
    if (
        not token_set.isdisjoint(OP_LITOTES_NEG)
        or "won't" in token_set
        or "far" in token_set
        or "nowhere" in token_set
        or "means" in token_set
    ):
        dn_vertex = _check_double_negation(clean_low, tokens, stems, morph_tags)
        if dn_vertex is not None:
            return _pack_result(clean, dn_vertex, 0.90, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3b: Deontic Square — Obligation Release -> may_be ---
    if _has_negated_deontic_release(clean_low, tokens, token_set, morph_tags):
        return _pack_result(clean, "may_be", 0.78, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- Single O(L) Lexical & Operator Feature Scan ---
    has_remove = (
        not token_set.isdisjoint(_PHRASAL_REMOVE_CUES)
        and bool(_RE_PHRASAL_REMOVE.search(clean_low))
    )
    has_block = False
    has_commit_verb = False
    has_capable = False
    has_neg_capable = False
    has_deontic_gain = False
    has_deontic_commit = False
    has_hyp = False
    has_causal_neg = False
    has_neg = False
    has_wont = False
    has_can = False
    has_should = False
    has_can_neg = False
    has_lets = False
    has_going_to = False
    has_have_to = False
    has_want_to = False
    has_no_ban = False

    n = len(tokens)
    for i, (tok, st, mt) in enumerate(zip(tokens, stems, morph_tags)):
        if tok == "won't":
            has_wont = True
            has_neg = True
        elif tok == "will" and i + 1 < n and tokens[i + 1] == "not":
            has_wont = True
            has_neg = True
        elif tok == "can":
            if i + 1 < n and tokens[i + 1] == "not":
                has_can_neg = True
                has_neg = True
            else:
                has_can = True
        elif tok == "let's":
            has_lets = True
        elif tok in ("going", "gonna"):
            if tok == "gonna" or (i + 1 < n and tokens[i + 1] == "to"):
                has_going_to = True
        elif tok in ("have", "has", "need", "needs", "ought") and i + 1 < n and tokens[i + 1] == "to":
            has_have_to = True
            has_deontic_gain = True
        elif tok in ("want", "wants", "plan", "plans", "planning", "intend", "intends") and i + 1 < n and tokens[i + 1] == "to":
            has_want_to = True
        elif tok in OP_NEG_TOKENS:
            if tok == "no" and i > 0 and tokens[i - 1] == "yes" and "yes/no" in clean_low:
                continue
            has_neg = True
            if tok == "no" and i + 1 < n and tokens[i + 1] not in ("longer", "more", "way", "need", "doubt", "problem", "issue", "worries", "field", "fields"):
                has_no_ban = True

        if mt == "NEG_CAPABLE":
            has_neg_capable = True
        elif mt == "DEONTIC_GAIN":
            has_deontic_gain = True

        if tok in OP_DEONTIC_GAIN:
            has_deontic_gain = True
        if tok == "should":
            has_should = True
        elif tok in OP_DEONTIC_COMMIT:
            has_deontic_commit = True
        if tok in OP_HYPOTHETICAL:
            has_hyp = True
        if st in OP_CAUSAL_NEG or tok in OP_CAUSAL_NEG:
            has_causal_neg = True
        if st in AEC_REMOVE or tok in AEC_REMOVE:
            _noun_guard = False
            if tok == "shed" and (
                (i > 0 and tokens[i - 1] in ("a", "an", "the", "residential", "garden", "storage", "wood", "metal", "tool", "backyard"))
                or (i + 1 < n and tokens[i + 1] in ("construction", "roof", "kit", "calculator", "door", "floor", "plans"))
            ):
                _noun_guard = True
            elif tok == "termination":
                _noun_guard = True
            if not _noun_guard:
                has_remove = True
        if st in AEC_BLOCK or tok in AEC_BLOCK:
            _block_guard = False
            if tok in ("conflict", "conflicts") and (
                (i > 0 and tokens[i - 1] in ("merge", "git", "edit", "naming", "version", "port", "interest", "schema"))
                or (i + 1 < n and tokens[i + 1] in ("dialog", "dialogs", "resolution", "resolver", "marker", "markers", "test", "frames"))
            ):
                _block_guard = True
            if not _block_guard:
                has_block = True
        if st in AEC_COMMIT or tok in AEC_COMMIT:
            has_commit_verb = True
        if st in AEC_CAPABLE or tok in AEC_CAPABLE:
            has_capable = True

    # --- CP3c: DNA_MISMATCH_REPAIR + CHEMICAL_PH_BUFFERING (`keep/stop/prevent ... from|against <X>`) ---
    if ("from" in token_set or "against" in token_set) and has_causal_neg:
        cf_v = _check_mmr_ph_buffer(tokens, stems, has_can_neg)
        if cf_v is not None:
            return _pack_result(clean, cf_v, 0.86 if cf_v == "can_be" else 0.90, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3d: Blocker Neutralization (CAUSAL_NEG o BLOCK -> can_be) ---
    if has_block and not has_can_neg and (has_causal_neg or has_wont or has_neg):
        if has_causal_neg or has_wont or any(
            tokens[i] in ("not", "never") and (i == 0 or tokens[i - 1] not in ("can", "must", "shall", "should", "ought"))
            for i in range(n)
        ):
            return _pack_result(clean, "can_be", 0.85, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3e: Deontic Prohibition (Box NOT P -> is_not) ---
    if has_neg and _has_deontic_prohibition(clean_low, tokens):
        if has_remove and not has_block:
            return _pack_result(clean, "will_be", 0.88, targets, quarantined=False, pivot_cue=pivot_cue)
        return _pack_result(clean, "is_not", 0.94, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3f: Analogy + Temporal Retro-Shift ---
    if _has_analogy(tokens, stems):
        if _has_past_frame(tokens):
            return _pack_result(clean, "was_like", 0.90, targets, quarantined=False, pivot_cue=pivot_cue)
        return _pack_result(clean, "is_like", 0.90, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3g: Deontic Gain Amplifier on Inner Substrate Polarity ---
    if has_remove and not has_hyp:
        if has_neg and not has_no_ban and not has_wont:
            return _pack_result(clean, "will_be", 0.86, targets, quarantined=False, pivot_cue=pivot_cue)
        if has_deontic_gain or has_deontic_commit or has_have_to or has_lets or tokens[0] in AEC_REMOVE or stems[0] in AEC_REMOVE or has_no_ban:
            return _pack_result(clean, "is_not", 0.95, targets, quarantined=False, pivot_cue=pivot_cue)
        if not has_can and not has_wont:
            return _pack_result(clean, "is_not", 0.86, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3h: STC_AMPK_SENSING — AMPK Resource Supply-vs-Demand Checkpoint (`cant_be`) ---
    if has_neg or not token_set.isdisjoint(_AMPK_GATE_TOKENS) or not token_set.isdisjoint(AMPK_RESOURCES):
        ampk_v = _check_ampk_resource_ratio(tokens, stems, token_set)
        if ampk_v is not None:
            return _pack_result(clean, ampk_v, 0.90, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3i: Lexical Privative Blocker (`cant_be`) ---
    if _has_privative_blocker(tokens, stems):
        return _pack_result(clean, "cant_be", 0.90, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3j: Volitional Refusal & Pruned Scope (`wont_be`) ---
    if _has_volitional_refusal(clean_low, tokens, token_set):
        return _pack_result(clean, "wont_be", 0.88, targets, quarantined=False, pivot_cue=pivot_cue)
    if has_wont:
        if _is_wont_physical_capacity(tokens, stems):
            return _pack_result(clean, "cant_be", 0.90, targets, quarantined=False, pivot_cue=pivot_cue)
        return _pack_result(clean, "wont_be", 0.90, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3k: Imperative Negation & Explicit Bans (`is_not`) ---
    if n >= 2 and ((tokens[0] == "do" and tokens[1] == "not") or tokens[0] == "never") and not has_block and not has_remove:
        return _pack_result(clean, "is_not", 0.90, targets, quarantined=False, pivot_cue=pivot_cue)
    if has_no_ban and not has_hyp and not has_can and not has_block:
        if not has_capable and not has_commit_verb:
            return _pack_result(clean, "is_not", 0.86, targets, quarantined=False, pivot_cue=pivot_cue)
    if tokens[0] == "not" and n <= 5 and not has_block:
        return _pack_result(clean, "is_not", 0.86, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3l: Hard Capability Blocker / Impossibility (`cant_be`) ---
    if has_can_neg or has_neg_capable or has_block or (has_neg and _has_negated_capable(tokens, stems)):
        return _pack_result(clean, "cant_be", 0.90, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3m: Epistemic / Exploratory Probe (`may_be`) ---
    if has_hyp:
        return _pack_result(clean, "may_be", 0.78, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3n: Locked Commitment & 1st-Person Progressive Commitment (`will_be`) ---
    if ("we" in token_set or "i" in token_set) and ("are" in token_set or "am" in token_set):
        prog_v = _has_1p_progressive_commitment(tokens, stems)
        if prog_v is not None:
            return _pack_result(clean, prog_v, 0.88, targets, quarantined=False, pivot_cue=pivot_cue)

    if has_deontic_gain or has_deontic_commit or has_lets or has_going_to or has_have_to or (has_want_to and not has_neg):
        return _pack_result(clean, "will_be", 0.90, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3o: Active Capability / Feasibility / Advisability (`can_be`) ---
    if has_can or has_should or (has_capable and not has_neg):
        return _pack_result(clean, "can_be", 0.85, targets, quarantined=False, pivot_cue=pivot_cue)

    # --- CP3p: Neutral / Unmarked Statement (`is`) ---
    return _pack_result(clean, "is", 0.0, targets if extract_targets_on_is else [], quarantined=False, pivot_cue=pivot_cue)


# =============================================================================
# 8. Public API: analyze_clause (RNA_RIBOSWITCH Cleavage + Proofread Dispatch)
# =============================================================================
def _cleave_clauses(clean: str) -> list[str]:
    """
    RNA_RIBOSWITCH: Directional Contrast, Correction & Concessive Cleavage.
    Fast-exits without regex if no contrast/correction delimiter is present.
    """
    has_comma = "," in clean
    if has_comma:
        mc = _RE_LEADING_CORRECTION.match(clean)
        if mc:
            right = mc.group(2).strip()
            parts = _cleave_clauses(right) if right else []
            return parts if parts else [clean]

        m = _RE_LEADING_CONCESSIVE.match(clean)
        if m:
            left = m.group(1).strip()
            right = m.group(2).strip()
            right_parts = [p.strip() for p in _RE_CLAUSE_PIVOT.split(right) if p and p.strip()]
            out = [left] if left else []
            out.extend(right_parts if right_parts else ([right] if right else []))
            return out if out else [clean]

    if (
        ";" in clean
        or "\u2014" in clean
        or "\u2013" in clean
        or "--" in clean
        or " - " in clean
        or has_comma
        or "but now" in clean.lower()
    ):
        parts = [p.strip() for p in _RE_CLAUSE_PIVOT.split(clean) if p and p.strip()]
    else:
        parts = [clean]

    if " and " in clean.lower() and (
        " never " in clean.lower() or " do not " in clean.lower() or " don't " in clean.lower()
    ):
        expanded: list[str] = []
        for part in parts:
            sub = [sp.strip() for sp in _RE_COORD_PROHIBIT.split(part) if sp and sp.strip()]
            expanded.extend(sub if sub else [part])
        return expanded if expanded else [clean]
    return parts if parts else [clean]


def _analyze_clean_sentence(
    clean: str,
    role: str = "user",
    extract_targets_on_is: bool = True,
) -> dict[str, Any]:
    """Internal fast path for already-cleaned sentences (zero duplicate regex work)."""
    if not clean:
        return {
            "vertex": "is", "x": 0.0, "y": 0.0, "r": 0.0,
            "coords": {"x": 0.0, "y": 0.0, "r": 0.0},
            "magnitude": 0.0, "targets": [], "split_clauses": [],
        }

    clean_low = clean.lower().replace("’", "'")

    # Whole-sentence TCELL_TWO_SIGNAL & counterfactual check before cleavage
    if _quick_offer_check(clean, clean_low) or (role == "assistant" and clean.endswith("?")):
        res = _pack_result(clean, "is", 0.0, [], quarantined=True)
        return {
            "vertex": "is", "x": 0.0, "y": 0.0, "r": 0.0,
            "coords": res["coords"], "magnitude": 0.0,
            "targets": [], "split_clauses": [res],
        }

    if _is_counterfactual_conditional(clean, clean_low):
        res = _evaluate_atomic_clause(clean, role=role, extract_targets_on_is=extract_targets_on_is)
        return {
            "vertex": res["vertex"], "x": res["x"], "y": res["y"], "r": res["r"],
            "coords": res["coords"], "magnitude": res["magnitude"],
            "targets": res["targets"], "split_clauses": [res],
        }

    raw_parts = _cleave_clauses(clean)

    # Single-clause fast path: tokenize ONCE!
    if len(raw_parts) <= 1:
        res = _evaluate_atomic_clause(raw_parts[0] if raw_parts else clean, role=role, extract_targets_on_is=extract_targets_on_is)
        return {
            "vertex": res["vertex"], "x": res["x"], "y": res["y"], "r": res["r"],
            "coords": res["coords"], "magnitude": res["magnitude"],
            "targets": res["targets"], "split_clauses": [res],
        }

    # Multi-clause: check whole-sentence third-party attribution before evaluating parts
    toks_full, raw_full = _tokenize_and_raw(clean_low)
    stems_full = [_stem(t) for t in toks_full]
    if _is_third_party_attributed(clean, clean_low, toks_full, stems_full):
        tgts = _extract_targets_from_raw(raw_full) if extract_targets_on_is else []
        res = _pack_result(clean, "is", 0.0, tgts, quarantined=True)
        return {
            "vertex": "is", "x": 0.0, "y": 0.0, "r": 0.0,
            "coords": res["coords"], "magnitude": 0.0,
            "targets": tgts, "split_clauses": [res],
        }

    split_results = [
        _evaluate_atomic_clause(p, role=role, extract_targets_on_is=extract_targets_on_is)
        for p in raw_parts
    ]

    # RNA_RIBOSWITCH: Right-hand dominance across contrast/concessive cleavage
    dominant = split_results[-1]
    if dominant["vertex"] == "is":
        for sr in reversed(split_results[:-1]):
            if sr["vertex"] != "is":
                dominant = sr
                break

    all_targets: list[str] = []
    seen_t: set[str] = set()
    for sr in split_results:
        for t in sr["targets"]:
            if t not in seen_t:
                seen_t.add(t)
                all_targets.append(t)

    return {
        "vertex": dominant["vertex"],
        "x": dominant["x"],
        "y": dominant["y"],
        "r": dominant["r"],
        "coords": dominant["coords"],
        "magnitude": dominant["magnitude"],
        "targets": all_targets,
        "split_clauses": split_results,
    }


def analyze_clause(text: str, role: str = "user") -> dict[str, Any]:
    """
    Analyze a clause or sentence into the Parableic 8-Vertex Field.
    Returns: {"vertex", "x", "y", "r", "coords", "magnitude", "targets", "split_clauses"}.
    """
    cleaned = text or ""
    if "```" in cleaned:
        cleaned = _RE_CODE_FENCE.sub("", cleaned)
    if "://" in cleaned:
        cleaned = _RE_URL.sub("", cleaned)
    clean = _RE_ROLE_PREFIX.sub("", cleaned.strip()).strip()
    return _analyze_clean_sentence(clean, role=role, extract_targets_on_is=True)


# =============================================================================
# 9. Public API: run_parable_session
#    MAPK_SCAFFOLD + BISTABLE_HYSTERESIS + STC_AMPK_SENSING + I1_FFL_FOLD_CHANGE
# =============================================================================
def _has_specific_overlap(shared: set[str]) -> bool:
    if not shared:
        return False
    if len(shared) >= 2:
        return True
    tok = next(iter(shared))
    return tok not in LOW_IDF_NOUNS and len(tok) >= 3


def _i1_ffl_affinity(
    shared_targets: set[str],
    token_freq: dict[str, int],
    delta_steps: int,
    prev_vertex: str,
    total_clauses: int,
    unique_targets: int,
    boost: float = 0.0,
    attenuation: float = 1.0,
) -> float:
    """
    I1_FFL_FOLD_CHANGE (Incoherent Feed-Forward Loop + Weber's Law):
      Fast activator (sum of epitope specificities) divided by slower session-level
      background repressor (token frequency + session density), yielding scale-invariant
      fold-change detection across short 4-turn and long 400-turn chats.
    """
    if not shared_targets:
        return 0.0
    bg_density = total_clauses / max(1, unique_targets)
    repressor_scale = 1.0 + 0.12 * math.log1p(max(0.0, bg_density - 1.5))

    raw = boost
    for t in shared_targets:
        freq = token_freq.get(t, 1)
        idf = 1.0 / (repressor_scale + math.log1p(max(0, freq - 2)))
        raw += idf * _token_specificity(t)

    hill = (raw ** HILL_N) / (HILL_KD ** HILL_N + raw ** HILL_N)
    # HISTONE_CHROMATIN + I1_FFL_FOLD_CHANGE: Methylated marks use Weber-Fechner log-time
    # persistence across 4-to-400+ turn horizons; acetylated marks decay normally.
    ds = max(0, delta_steps)
    gamma = VERTEX_DECAY.get(prev_vertex, 0.08) / (1.0 + 0.15 * math.log1p(max(0, total_clauses // 10)))
    if CHROMATIN_TIER.get(prev_vertex) == "methylated":
        eff_delta = float(ds) if ds <= 4 else (4.0 + math.log1p(ds - 4))
        decay = math.exp(-gamma * eff_delta)
        if prev_vertex in ("will_be", "is_not"):
            decay = max(0.65, decay)
    else:
        decay = math.exp(-gamma * ds)
    return hill * decay * attenuation


def run_parable_session(turns: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Execute multi-turn Parableic 8-Vertex compositional session tracking with:
      - CRISPR_PAM_SEED + KINETIC_PROOFREADING fast clause dissociation
      - TCELL_TWO_SIGNAL anergy quarantine
      - MAPK_SCAFFOLD multi-hop pivot channeling across dropped intermediate nouns
      - BISTABLE_HYSTERESIS commitment lock & irreversible retirement
      - STC_AMPK_SENSING retroactive synaptic tag capture
      - I1_FFL_FOLD_CHANGE scale-invariant tether affinity
    """
    vertices: list[dict[str, Any]] = []
    vertex_ids: list[int] = []
    cancelled: list[dict[str, Any]] = []
    cancelled_ids: set[int] = set()
    tensions: list[dict[str, Any]] = []
    pivots: list[dict[str, Any]] = []
    regressions: list[dict[str, Any]] = []
    diagonal_oppositions: list[dict[str, Any]] = []
    consolidated_tags: list[dict[str, Any]] = []

    bucket_map: dict[str, list[dict[str, Any]]] = {
        "cancelled": cancelled,
        "tensions": tensions,
        "pivots": pivots,
        "regressions": regressions,
        "diagonal_oppositions": diagonal_oppositions,
    }

    epitope_buckets: dict[str, list[dict[str, Any]]] = {}
    # MAPK_SCAFFOLD: scaffold_buckets maps inherited high-IDF targets -> `is_not` records for GREEN pivots
    scaffold_buckets: dict[str, list[dict[str, Any]]] = {}
    # MAPK_SCAFFOLD: co-occurring high-IDF target complexes from user sentences
    cooccur_scaffold: dict[str, list[str]] = {}
    # STC_AMPK_SENSING: decaying synaptic tags from early weak clues (`may_be` / `can_be`)
    synaptic_tags: dict[str, list[dict[str, Any]]] = {}

    token_freq: dict[str, int] = {}
    seen_tethers: set[tuple[str, str]] = set()
    clause_counter = 0
    sent_counter = 0

    for turn in turns or []:
        t_idx = int(turn.get("idx", 0))
        role = str(turn.get("role", "user")).lower()
        raw_text = str(turn.get("text", "") or "").strip()
        if not raw_text:
            continue

        clean_text = raw_text
        if "```" in clean_text:
            clean_text = _RE_CODE_FENCE.sub("", clean_text)
        if "://" in clean_text:
            clean_text = _RE_URL.sub("", clean_text)
        if len(clean_text) > MAX_TURN_CHARS:
            clean_text = clean_text[:MAX_TURN_CHARS]

        cur_role = role
        turn_clauses = 0

        for line in clean_text.splitlines():
            if turn_clauses >= MAX_CLAUSES_PER_TURN:
                break
            ls = line.strip()
            if not ls:
                continue
            if ls[0] == "[" and _RE_META_HEADER.match(ls):
                continue
            if _RE_ASSISTANT_LINE.match(ls):
                cur_role = "assistant"
                ls = _RE_ASSISTANT_LINE.sub("", ls).strip()
            elif _RE_USER_LINE.match(ls):
                cur_role = "user"
                ls = _RE_USER_LINE.sub("", ls).strip()
            if not ls:
                continue
            ls_low = ls.lower()
            if (
                "more_horiz" in ls_low
                or "keep_pin" in ls_low
                or "thumb_up" in ls_low
                or "thumb_down" in ls_low
                or "unfold_more" in ls_low
                or "content_copy" in ls_low
                or (cur_role == "assistant" and _RE_UI_CHROME_LINE.match(ls))
            ):
                continue

            for sent in _RE_SENT_SPLIT.split(ls):
                if turn_clauses >= MAX_CLAUSES_PER_TURN:
                    break
                s = sent.strip()
                if not s:
                    continue
                if cur_role == "assistant" and (s.endswith("?") or _quick_offer_check(s, s.lower())):
                    continue

                s_id = sent_counter
                sent_counter += 1
                s_low = s.lower()
                is_bridge = cur_role == "user" and (
                    " serves as " in s_low or " acts as " in s_low or " works as " in s_low
                    or " is our " in s_low or " is the " in s_low or " used for " in s_low
                )
                analyzed = _analyze_clean_sentence(s, role=cur_role, extract_targets_on_is=is_bridge)
                sub_clauses = analyzed["split_clauses"] or [analyzed]

                for sc in sub_clauses:
                    if turn_clauses >= MAX_CLAUSES_PER_TURN:
                        break
                    turn_clauses += 1

                    v = sc["vertex"]
                    if sc.get("quarantined", False):
                        continue
                    if v == "is":
                        if is_bridge:
                            b_tgts = [t for t in sc["targets"] if t not in LOW_IDF_NOUNS and len(t) >= 3]
                            if 2 <= len(b_tgts) <= 8:
                                for idx_a, ta in enumerate(b_tgts):
                                    nbrs = cooccur_scaffold.setdefault(ta, [])
                                    for idx_b, tb in enumerate(b_tgts):
                                        if idx_a != idx_b and tb not in nbrs:
                                            nbrs.append(tb)
                                            if len(nbrs) > MAX_SCAFFOLD_NEIGHBORS:
                                                del nbrs[0]
                        continue

                    t_list = sc["targets"]
                    t_set = set(t_list)
                    for tok in t_set:
                        token_freq[tok] = token_freq.get(tok, 0) + 1

                    # High-IDF specific targets for MAPK_SCAFFOLD complex registration
                    specific_tgts = [t for t in t_list if t not in LOW_IDF_NOUNS and len(t) >= 3]
                    if cur_role == "user" and 2 <= len(specific_tgts) <= 8:
                        for idx_a, ta in enumerate(specific_tgts):
                            nbrs = cooccur_scaffold.setdefault(ta, [])
                            for idx_b, tb in enumerate(specific_tgts):
                                if idx_a != idx_b and tb not in nbrs:
                                    nbrs.append(tb)
                                    if len(nbrs) > MAX_SCAFFOLD_NEIGHBORS:
                                        del nbrs[0]

                    chromatin = CHROMATIN_TIER.get(v, "acetylated")
                    rec = {
                        "id": clause_counter,
                        "sent_id": s_id,
                        "turn_idx": t_idx,
                        "role": cur_role,
                        "vertex": v,
                        "text": sc["text"],
                        "coords": sc["coords"],
                        "magnitude": sc["magnitude"],
                        "targets": t_list,
                        "target_set": t_set,
                        "chromatin": chromatin,
                        "active": True,
                        "locked": (chromatin == "methylated" and v in ("will_be", "is_not") and sc["magnitude"] >= HYSTERESIS_LOCK_ENTER),
                    }
                    clause_counter += 1
                    vertex_ids.append(rec["id"])
                    vertices.append({
                        "turn_idx": t_idx,
                        "role": cur_role,
                        "vertex": v,
                        "text": sc["text"],
                        "coords": sc["coords"],
                        "magnitude": sc["magnitude"],
                        "targets": t_list,
                    })

                    unique_tgts = len(token_freq)

                    # --- STC_AMPK_SENSING: Synaptic Tagging & Retroactive Capture ---
                    if v in ("will_be", "is_not") and sc["magnitude"] >= HYSTERESIS_FLIP_EXIT:
                        tag_candidates: dict[int, dict[str, Any]] = {}
                        for tgt in t_set:
                            tlist = synaptic_tags.get(tgt)
                            if tlist:
                                for tag in tlist:
                                    if not tag["captured"] and tag["id"] < rec["id"]:
                                        tag_candidates[tag["id"]] = tag
                        for tag in tag_candidates.values():
                            # UBIQUITIN_DEGRON: Evict expired synaptic tags beyond degron window
                            if (t_idx - tag["turn_idx"]) > DEGRON_MAX_AGE_TURNS:
                                tag["captured"] = True
                                continue
                            shared_tag = tag["target_set"] & t_set
                            if not _has_specific_overlap(shared_tag):
                                continue
                            delta_t = max(0, (t_idx - tag["turn_idx"]) + (s_id - tag["sent_id"]))
                            cap_aff = _i1_ffl_affinity(
                                shared_tag, token_freq, delta_t, tag["vertex"],
                                clause_counter, unique_tgts,
                            )
                            if cap_aff >= STC_CAPTURE_THRESHOLD:
                                tag["captured"] = True
                                consolidated_tags.append({
                                    "tag_vertex": tag["vertex"],
                                    "capture_vertex": v,
                                    "from_turn": tag["turn_idx"],
                                    "to_turn": t_idx,
                                    "from_text": tag["text"],
                                    "to_text": rec["text"],
                                    "shared_targets": sorted(shared_tag),
                                    "capture_strength": round(cap_aff, 3),
                                })

                    # --- O(1) Direct Epitope Candidate Lookup ---
                    candidates: dict[int, tuple[dict[str, Any], set[str], float]] = {}
                    for tgt in t_set:
                        prior_list = epitope_buckets.get(tgt)
                        if prior_list:
                            for prior in prior_list:
                                if prior["active"] and prior["id"] < rec["id"]:
                                    pid = prior["id"]
                                    if pid not in candidates:
                                        candidates[pid] = (prior, prior["target_set"] & t_set, 1.0)

                    # --- MAPK_SCAFFOLD: Multi-Hop Channeling for GREEN Pivots (`is_not -> can_be`) ---
                    if v == "can_be":
                        for tgt in specific_tgts:
                            scaf_priors = scaffold_buckets.get(tgt)
                            if scaf_priors:
                                for prior in scaf_priors:
                                    pid = prior["id"]
                                    if prior["active"] and pid < rec["id"] and pid not in candidates:
                                        scaf_shared = prior["scaffold_set"] & t_set
                                        if _has_specific_overlap(scaf_shared):
                                            candidates[pid] = (prior, scaf_shared, SCAFFOLD_ATTENUATION)

                    # Track targets inherited by an `is_not` via BLUE cancellation or co-occurrence scaffold
                    inherited_scaffold: set[str] = set()

                    # RG_SPINGLASS_PHYSARUM: Collect qualifying edges and keep highest-conductance per (bucket, primary_target)
                    best_edges: dict[tuple[str, str], tuple[float, dict[str, Any], dict[str, Any], str, str, list[str]]] = {}
                    for prior, shared, atten in candidates.values():
                        rule = TETHER_RULES.get((prior["vertex"], v))
                        if rule is None:
                            continue
                        if not _has_specific_overlap(shared):
                            continue

                        bucket_name, color = rule

                        # HISTONE_CHROMATIN + BISTABLE_HYSTERESIS: Locked methylated commitments resist weak/acetylated noise
                        if bucket_name == "cancelled" and prior["locked"]:
                            if rec["chromatin"] != "methylated" or rec["magnitude"] < HYSTERESIS_FLIP_EXIT:
                                continue

                        delta_steps = max(0, (t_idx - prior["turn_idx"]) + (s_id - prior["sent_id"]))
                        boost = 0.25 if (bucket_name == "pivots" and sc.get("pivot_cue")) else 0.0
                        affinity = _i1_ffl_affinity(
                            shared, token_freq, delta_steps, prior["vertex"],
                            clause_counter, unique_tgts, boost=boost, attenuation=atten,
                        )
                        if affinity < HILL_THRESHOLD:
                            continue

                        shared_sorted = sorted(shared)
                        dedup_key = (bucket_name, tuple(shared_sorted), prior["id"], rec["id"])
                        if dedup_key in seen_tethers:
                            continue
                        prev_best = best_edges.get(dedup_key)
                        if prev_best is None or affinity > prev_best[0]:
                            best_edges[dedup_key] = (affinity, prior, rec, bucket_name, color, shared_sorted)

                    for dedup_key, (affinity, prior, _, bucket_name, color, shared_sorted) in best_edges.items():
                        seen_tethers.add(dedup_key)
                        event = {
                            "color": color,
                            "from_vertex": prior["vertex"],
                            "to_vertex": v,
                            "from_turn": prior["turn_idx"],
                            "to_turn": t_idx,
                            "from_text": prior["text"],
                            "to_text": rec["text"],
                            "shared_targets": shared_sorted,
                            "affinity": round(affinity, 3),
                        }
                        bucket_map[bucket_name].append(event)

                        if bucket_name == "cancelled":
                            # UBIQUITIN_DEGRON + BISTABLE_HYSTERESIS: Poly-ubiquitinate retired commitment/constraint + MAPK handoff
                            prior["active"] = False
                            cancelled_ids.add(prior["id"])
                            prior["locked"] = False
                            if prior["vertex"] == "will_be" and v == "is_not":
                                for pt in prior["target_set"]:
                                    if pt not in LOW_IDF_NOUNS and len(pt) >= 3:
                                        inherited_scaffold.add(pt)

                    # Register MAPK_SCAFFOLD bridge for `is_not` records
                    if v == "is_not":
                        for stgt in specific_tgts:
                            for nbr in cooccur_scaffold.get(stgt, ()):
                                if nbr not in LOW_IDF_NOUNS and len(nbr) >= 3:
                                    inherited_scaffold.add(nbr)
                        inherited_scaffold -= t_set
                        if inherited_scaffold:
                            rec["scaffold_set"] = inherited_scaffold
                            for stgt in inherited_scaffold:
                                sb = scaffold_buckets.setdefault(stgt, [])
                                sb.append(rec)
                                if len(sb) > MAX_RECEPTOR_OCCUPANTS:
                                    del sb[0]

                    # Register STC decaying synaptic tag for weak early clues (`may_be` / `can_be`)
                    if v in ("may_be", "can_be") and cur_role == "user" and specific_tgts:
                        tag_rec = {
                            "id": rec["id"],
                            "sent_id": s_id,
                            "turn_idx": t_idx,
                            "vertex": v,
                            "text": sc["text"],
                            "target_set": set(specific_tgts),
                            "captured": False,
                        }
                        for stgt in specific_tgts:
                            tb = synaptic_tags.setdefault(stgt, [])
                            # UBIQUITIN_DEGRON: Lazy proteasome sweep of captured/expired tags
                            if len(tb) >= MAX_RECEPTOR_OCCUPANTS:
                                tb[:] = [x for x in tb if not x["captured"] and (t_idx - x["turn_idx"]) <= DEGRON_MAX_AGE_TURNS]
                            tb.append(tag_rec)
                            if len(tb) > MAX_RECEPTOR_OCCUPANTS:
                                del tb[0]

                    for tgt in t_set:
                        bucket = epitope_buckets.setdefault(tgt, [])
                        # UBIQUITIN_DEGRON: Lazy proteasome sweep of poly-ubiquitinated (cancelled) commitments
                        if len(bucket) >= MAX_RECEPTOR_OCCUPANTS:
                            bucket[:] = [b for b in bucket if b["active"]]
                        bucket.append(rec)
                        if len(bucket) > MAX_RECEPTOR_OCCUPANTS:
                            del bucket[0]

    # Build clean active ledgers across all 8 vertices (excluding BLUE-cancelled commitments)
    active_by_vertex: dict[str, list[str]] = {
        "will_be": [],
        "is_not": [],
        "can_be": [],
        "cant_be": [],
        "wont_be": [],
        "may_be": [],
        "is_like": [],
        "was_like": [],
    }
    seen_ledger: dict[str, set[str]] = {k: set() for k in active_by_vertex}

    for vid, vrec in zip(vertex_ids, vertices):
        v = vrec["vertex"]
        if v not in active_by_vertex:
            continue
        txt = vrec["text"]
        if vid in cancelled_ids:
            continue
        if txt not in seen_ledger[v]:
            seen_ledger[v].add(txt)
            active_by_vertex[v].append(txt)

    frustration_energy = round(
        sum(float(t.get("affinity", 0.5)) for t in tensions)
        + 0.5 * sum(float(d.get("affinity", 0.5)) for d in diagonal_oppositions),
        4,
    )

    return {
        "vertices": vertices,
        "cancelled": cancelled,
        "tensions": tensions,
        "pivots": pivots,
        "regressions": regressions,
        "diagonal_oppositions": diagonal_oppositions,
        "consolidated_tags": consolidated_tags,
        "frustration_energy": frustration_energy,
        "will_be": active_by_vertex["will_be"],
        "is_not": active_by_vertex["is_not"],
        "can_be": active_by_vertex["can_be"],
        "cant_be": active_by_vertex["cant_be"],
        "wont_be": active_by_vertex["wont_be"],
        "may_be": active_by_vertex["may_be"],
        "is_like": active_by_vertex["is_like"],
        "was_like": active_by_vertex["was_like"],
    }


analyze_conversation = run_parable_session
