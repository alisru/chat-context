#!/usr/bin/env python3
"""Generate clean 7x7x7 (343-cell) epistemic definition matrix skeletons.

Usage:
    python scripts/scaffold_7x7x7.py Mother Son Daughter
    python scripts/scaffold_7x7x7.py --out-dir canvases Mother
"""
from __future__ import annotations

import argparse
from pathlib import Path

PLANES = [
    ("Q1", "Meta-Physical Plane", "WHO", "identity, agent, role holder, beneficiary"),
    ("Q2", "Possible Plane", "WHAT", "potential, options, hypotheses, substance"),
    ("Q3", "Physical Plane", "WHERE", "space, boundary, physical form, location"),
    ("Q4", "Lyrical Plane", "WHY", "meaning, purpose, resonance, narrative pull"),
    ("Q5", "Logical Plane", "HOW", "mechanism, rule, count, consistency, method"),
    ("Q6", "Historical Plane", "CAUSE", "origin, lineage, sequence, past record"),
    ("Q7", "Emotive Plane", "EFFECT", "lived impact, feeling, weight, consequence"),
]

DEFAULT_DEFS = {
    "Father": "Father is the verificative, seeding, and standard-setting role. At the epistemic level, Father names the source rule that marks a boundary, records what holds up under test, and transmits a verified standard forward so the next generation does not start from zero.",
    "Mother": "Mother is the generative, receptive, and nurturing role. At the epistemic level, Mother names the living container that receives a raw seed or hypothesis, supplies the conditions for it to grow, protects it while it is still fragile, and shapes abstract form into something that can survive in reality.",
    "Son": "Son is the active, outward-directed, and hypothesis-testing offspring role. At the epistemic level, Son names the new agent formed from both the transmitted standard (Father) and the shaping ground (Mother), who carries those rules into action, tests them against unmapped territory, and eventually produces verified work or reveals where the old standard breaks.",
    "Daughter": "Daughter is the generative, horizon-sensing, and synthesizing offspring role. At the epistemic level, Daughter names the new agent formed from both the transmitted standard (Father) and the shaping ground (Mother), who holds open the unsaid or overlooked possibilities, integrates what has been inherited with lived context, and creates new space where fresh ideas and people can take root.",
}


def build_skeleton(role: str, core_def: str = "") -> str:
    role_clean = role.strip()
    desc = core_def.strip() or DEFAULT_DEFS.get(
        role_clean,
        f"{role_clean} 7x7x7 epistemic definition matrix. Replace with the role's core definition.",
    )
    lines: list[str] = [
        f"# {role_clean}: 7x7x7 Epistemic Definition Matrix",
        "",
        "## Core Definition",
        desc,
        "",
        "## Canonical 7-Plane Key (Strictly Orthogonal)",
    ]
    for code, name, word, gloss in PLANES:
        lines.append(f"* {code}: {name} ({word}) - {gloss}")

    lines += [
        "",
        "## Progress Tracker (49 Blocks x 7 Cells = 343 Total)",
        "| Plane | q1 (WHO) | q2 (WHAT) | q3 (WHERE) | q4 (WHY) | q5 (HOW) | q6 (CAUSE) | q7 (EFFECT) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for code, _name, word, _gloss in PLANES:
        lines.append(f"| {code} ({word}) | [ ] | [ ] | [ ] | [ ] | [ ] | [ ] | [ ] |")

    for qi, (qcode, qname, qword, _qgloss) in enumerate(PLANES, start=1):
        lines += ["", f"## {qcode}: The {qname} ({qword})"]
        for si, (_scode, _sname, sword, _sgloss) in enumerate(PLANES, start=1):
            lines += ["", f"### {qcode}.{si}: {qword} of {sword}"]
            for ci, (_ccode, _cname, cword, _cgloss) in enumerate(PLANES, start=1):
                lines += [
                    "",
                    f"#### {qi}.{si}.{ci} ({qword} of {sword} of {cword})",
                    "[Pending]",
                ]

    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate 7x7x7 Markdown canvas skeletons.")
    parser.add_argument("roles", nargs="+", help="Role names (e.g. Mother Son Daughter)")
    parser.add_argument("--out-dir", default=".", help="Output directory")
    args = parser.parse_args()

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    for role in args.roles:
        slug = role.strip().lower().replace(" ", "_")
        out_path = out_dir / f"{slug}_7x7x7_matrix.md"
        out_path.write_text(build_skeleton(role), encoding="utf-8")
        print(f"Wrote {out_path} ({len(out_path.read_text(encoding='utf-8').splitlines())} lines)")


if __name__ == "__main__":
    main()
