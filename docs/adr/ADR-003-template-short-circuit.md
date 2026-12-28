# ADR-003: Template short-circuit for four deterministic turns

- Status: Accepted
- Date: 2026-12-28
- Context: cost and latency lever on one agent; brief names the four templates.

## Context

Four kinds of agent turns are fully determined by state, not by caller phrasing:

1. **greeting** (call opening; no caller input yet),
2. **verification prompt** (reprompt after missing or mismatched facts — the text is fixed by policy),
3. **link confirmation** (after `send_payment_link` succeeds),
4. **closing** (terminal outcomes: PTP recorded, verification failed, wrong number, escalated, hostile ended, callback scheduled, no response, no agreement).

Sending these through an LLM adds tokens and an LLM TTFT hop for language the state machine already knows, and risks the model paraphrasing a legally-shaped line (e.g. dropping "this call may be recorded").

## Decision

- `messages.py` owns bilingual (en/ar) versions of the four template kinds. The orchestrator speaks them directly when `use_templates=True` — **zero LLM call / zero tokens**.
- The same code path with `use_templates=False` calls the brain (`compose` on `SimulateBrain`, or a chat completion on the real adapter) to produce the same line, so the lever can be measured like-for-like over all 25 scenarios.
- The lever is deliberately scoped to **exactly these four kinds**. Verification-fact turns are parsed deterministically (no LLM at all); policy refusals and tool-failure messages are guardrail messages produced by code in both modes so they do not contaminate the lever's measurement.
- Latency note: on tool turns the LLM is still called once to interpret the caller's request (e.g. "send me the link" → `request_link`); the template replaces the *confirmation* completion, which in this single-hop architecture is folded into the same hop. Only turns with no interpretation at all (mismatch reprompts, verification-failed close) have a true zero-LLM waterfall (configured p50 TTFB 173.19 ms vs 357.40 ms).

## Consequences (measured — see `reports/cost.md`)

- Total LLM tokens per call: **7,257.0 → 3,959.4 (−3,297.6, −45.4%)**; LLM calls per call: **4.04 → 2.88** (−1.16).
- LLM cost per call under the **illustrative** price table: $0.001178 → $0.000638. Total cost including illustrative ASR/TTS: $0.021908 → $0.021368 (−2.5%) — TTS dominates total cost in that table, so the lever is an LLM saving, not a total-cost headline.
- Per-kind savings over 25 calls: greeting 29,986 tokens; verification_prompt 3,737; link_confirmation 25,715; closing 69,668.
- **Negative**: less wording variation; each template needs maintaining in both languages; templates cannot personalise phrasing beyond the slot values (amount, date, callback time). Digits stay Western in both languages (common in UAE bilingual SMS/calls; flag for localisation review).
- **Reversibility**: high — flipping `use_templates` restores LLM generation for every template turn; the token counter and report already show both states.

## Alternatives rejected

1. **Always LLM for every turn** (baseline / lever OFF) — higher token cost and variable compliance-sensitive lines; kept as the measurement baseline.
2. **Fully scripted IVR with no LLM** — cheapest, but cannot negotiate, answer "how much do I owe", handle code-switching or dispute phrasing; contradicts the product goal.
3. **Prompt caching / smaller model for deterministic turns** — vendor-dependent, unmeasurable locally, and still pays a network hop; a string table is strictly cheaper and faster for fixed text.
4. **Caching LLM outputs keyed by state** — same effect as a template with less control and an extra cache layer; the text is already static, so the cache entry would *be* a template.
