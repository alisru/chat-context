---
name: learn
description: "Audit the current conversation against the user's goals to identify successes, failures, opportunities for new skills, and upgrades needed for existing skills used in earlier turns, and immediately apply verified skill upgrades via skills:u"
---

### learn

Audit the current conversation against the user's goals to identify successes, failures, opportunities for new skills, and upgrades needed for existing skills used in earlier turns, and immediately apply verified skill upgrades via skills:update_skill. Use when the user invokes /learn, asks for a chat retrospective, wants to audit what worked or failed in the session, or asks what skills should be created or upgraded based on the conversation.

#### Instructions

# Learn

Retrospectively audit the conversation history against the user's explicit and implicit goals to surface successes, failures, new skill opportunities, and required upgrades to existing skills — and **apply upgrades to existing skills immediately** instead of only proposing them.

## When to Use

- The user invokes `/learn` or asks to run a learning audit on the chat.

- The user wants to review what worked, what failed, and why across recent turns.

- The user wants to turn recurring failures or workflows into updated or new skills.

## Steps

1. **Reconstruct User Intent:** Scan the conversation history to summarize the user's core goals, constraints, preferences, and any course corrections or friction points expressed across turns.

2. **Audit Successes and Failures:** Evaluate each major turn or deliverable against the user's intent.

- **Successes:** Identify what worked cleanly, met constraints, or delivered high value, and note why it worked.

- **Failures and Friction:** Identify where outputs missed constraints, required retries, left half-wired/zombie UI, misunderstood intent, or fell short. Pinpoint the exact root cause.

3. **Audit Existing Skills Used in the Chat & Apply Upgrades Immediately:**

- Call `lookup_skills` on every user skill invoked or relevant to the failures/lessons in the session.

- Whenever an existing user skill missed an edge case, lacked a hard guardrail, or allowed a failure mode that occurred in the chat, **immediately call `skills:update_skill` in the same turn** to patch that skill with the concrete, concise guardrail.

- Never end a `/learn` pass by asking "Want me to apply these upgrades now?" for existing skills — applying verified upgrades to existing skills IS the primary job of `/learn`.

4. **Audit for New Skill Potential:** Look for recurring, multi-step, or fragile workflows from the chat that are not already covered by an existing skill.

- Only propose or create a new skill when the workflow is repeatable, structured, and non-trivial. Skip one-off tasks.

- If the user explicitly asked to create new skills too, call `skills:save_skill` immediately; otherwise list the proposed new skill name, trigger, and scope cleanly.

5. **Report Exact Changes Applied:** Present a concise, factual summary listing:

- Exact root causes found in the session.

- Exact skills updated (with `"status": "updated"` confirmed and a 1-line diff summary per skill).

- Any optional new skill candidates (only if genuinely needed).

## Gotchas

- **Never defer updates to existing skills:** Do NOT ask for confirmation before updating existing user skills during `/learn` — load them via `lookup_skills`, patch them cleanly via `skills:update_skill`, and report what was updated.

- Do not manufacture failures or skill ideas if the chat was smooth. Explicitly state when no upgrades are needed.

- Focus on systemic, reusable engineering and workflow guardrails rather than one-off session data.

- Preserve exact existing skill `name` values and keep skills concise so rules stay high-signal.

See more
