"""Refresh empirical voice statistics from chat_context/data/chats.sqlite."""
import re
import sqlite3
from collections import Counter
from pathlib import Path

DB_PATH = Path(__file__).resolve().parents[3] / "chat_context" / "data" / "chats.sqlite"

SLANG = [
    "pls", "idk", "tho", "im", "ive", "dont", "cant", "wont", "isnt", "arent",
    "didnt", "doesnt", "thats", "whats", "theyre", "youre", "kinda", "smth",
    "w/e", "rn", "tbh", "bro", "lol", "yeah", "nah", "oh", "ah", "wait",
]
UI_NOISE_OPENERS = {"you said", "gave feedback", "start research", "used gemini", "new chat"}


def analyze():
    con = sqlite3.connect(DB_PATH)
    rows = con.execute("SELECT text FROM messages WHERE role='user' AND text IS NOT NULL").fetchall()
    con.close()

    prompts = [r[0].strip() for r in rows if r[0] and len(r[0].strip()) >= 3]
    authentic = [
        p for p in prompts
        if not p.startswith("<Automated scheduled")
        and not p.startswith("Created Gemini Canvas")
        and not p.startswith("{")
        and len(p) <= 1500
    ]
    n = len(authentic)
    lower_starts = sum(1 for p in authentic if p[0].islower())
    no_end_punct = sum(1 for p in authentic if p[-1].isalnum())
    wcs = sorted(len(p.split()) for p in authentic)

    wfreq = Counter()
    ofreq = Counter()
    for p in authentic:
        toks = re.findall(r"[a-zA-Z0-9'/]+", p.lower())
        wfreq.update(toks)
        if toks:
            op = " ".join(toks[:2])
            if op not in UI_NOISE_OPENERS:
                ofreq[op] += 1

    print(f"Total user messages: {len(prompts)} | Authentic (<=1500 chars): {n}")
    print(f"Lowercase starts: {lower_starts}/{n} ({100*lower_starts/n:.1f}%)")
    print(f"No trailing punct: {no_end_punct}/{n} ({100*no_end_punct/n:.1f}%)")
    print(f"Mean words: {sum(wcs)/max(1,n):.1f} | Median words: {wcs[n//2]}")
    print("Shorthand counts:", {k: wfreq[k] for k in SLANG if wfreq[k] >= 10})
    print("Top openers:", ofreq.most_common(15))


if __name__ == "__main__":
    analyze()
