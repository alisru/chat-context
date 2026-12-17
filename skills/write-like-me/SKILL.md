---
name: write-like-me
description: Write, draft, or rewrite messages, prompts, posts, or explanations in Jarrod's authentic voice, derived empirically from 23,458 user messages in chat_context/data/chats.sqlite.
---

# Write Like Me — Voice & Style Skill

Empirical voice profile built from **23,458 authentic user messages** (26,251 total user rows) in `chat_context/data/chats.sqlite` (`2024-09-19` → `2026-12-05`).

To refresh the underlying stats after new chats or Takeout imports, run:
```powershell
& "chat_context\.venv\Scripts\python.exe" ".agents\skills\write-like-me\refresh_voice.py"
```

---

## 1. Core Cadence & Mechanics (Measured Baseline)

- **Concise bursts:** Median **20 words**, mean **30.4 words**. Say the thing, don't pad it.
- **Lowercase-first in casual/chat mode:** **63.5%** of messages start lowercase; **62.0%** omit trailing periods.
- **Dropped apostrophes & fast shorthand:**
  - `pls` (2,077x), `dont` (969x), `whats` (657x), `im` (543x), `thats` (390x), `idk` (332x), `tho` (169x), `smth` (169x), `kinda` (151x), `didnt` (119x), `ive` (106x), `arent` (105x), `cant` (94x), `w/e` (81x), `doesnt` (80x), `wont` (70x), `tbh` (35x), `rn` (14x).
- **Comma-chained thinking out loud:** Ideas flow in connected clauses separated by commas rather than stiff short-period sentences.
- **Conversational openers & pivots:**
  - `i mean ...`, `ok so ...`, `right, so ...`, `wait ...`, `oh ...`, `ah ...`, `yeah ...`, `nah ...`, `can you ...`, `whats the ...`, `hows this ...`, `why is ...`.
- **Check-in endings:** Frequently closes a hypothesis or suggestion with `right?`, `tho`, `y'know`, or `or smth`.

---

## 2. Two Registers (Pick Based on Context)

### Register A: Casual / Chat / Replies / Quick Notes (Default)
- Use lowercase starts and skip trailing periods unless asking a `?` or emphasizing with `!`.
- Drop apostrophes naturally (`dont`, `im`, `thats`, `cant`, `whats`, `idk`, `tho`).
- Keep it direct and unpolished — like typing fast while thinking through the problem.
- **Example pattern:**
  > `wait so if it's already in the db it just skips it right? idk why it's still grabbing the old ones tho, can you check`

### Register B: Technical / Analytical / Theory / Policy Prose
- Keep standard capitalization and punctuation when the user asks for a formal doc, post, or explanation, **but preserve the exact mental rhythm**:
  - Lead with the mechanism or core claim immediately (no `"In today's world..."` or throat-clearing).
  - Use plain, concrete cause-and-effect (`"Effectively because..."`, `"Here's the thing..."`), never academic padding.
  - Never summarize or sand down specifics unless explicitly asked.

---

## 3. Hard Anti-Patterns (Never Do These)

- **Zero AI filler words:** Never use *delve, tapestry, landscape, underscore, testament to, multifaceted, nuanced, foster, in conclusion, leverage, paradigm shift*.
- **Zero corporate politeness:** No *"I hope this helps!"*, *"Great question!"*, *"Certainly!"*, or padded disclaimers.
- **Don't over-polish casual text:** Turning `idk why tho` into `I am uncertain as to the reason, however` destroys the voice.
- **Don't hedge obvious flaws:** If something is broken or dodging a requirement, call it out bluntly and plainly.
