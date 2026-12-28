# ADR-001: Single agent with four tools vs a multi-agent pipeline

- Status: Accepted
- Date: 2026-12-28
- Context: bilingual real-time voice collections call; ~350 ms TTFB bar; showcase scope; one developer.

## Context

A collections call has distinct phases — greet/verify, disclose and negotiate, schedule/log, escalate — and it is tempting to give each phase its own agent (a verifier agent, a negotiator agent, a compliance supervisor agent). The non-negotiable constraints are:

1. **Latency**: the bar is time-to-first-audio after the caller stops speaking. Every extra LLM round trip in a turn adds directly to TTFB (a realistic second hop costs 150–400 ms — already at or past the whole budget).
2. **Correctness of hard rules**: no balance before verification; 2 failed attempts close the call; PTP policy (≤14 days, ≥20%); dispute/request-human → escalate and stop; idempotent PTP logging. These must hold whatever the model says.
3. **Eval-ability**: 25 scripted scenarios with assertions must be deterministic to run and easy to reason about.

## Decision

**One LLM-backed agent, one deterministic state machine, four tools.**

- The state machine (`agent.py`) owns phase transitions and all hard gates: verification comparison (deterministic digit parsing, not an LLM judgement), 2-strike close, escalation stop, outcome.
- The LLM (`brain.py`, `simulate` by default) does interpretation + spoken phrasing for non-template turns and gets an account summary **only after successful verification** (`prompts.py`: the system prompt literally omits balance/due date while unverified).
- Four tools with JSON-schema validation and explicit error codes (`send_payment_link`, `schedule_callback`, `escalate_to_human`, `log_promise_to_pay`). Policy lives inside `log_promise_to_pay`; verification precondition lives inside every account-bound tool; a refused call is never written.
- A second, independent layer — the output guard (`brain.leaks_balance`) — scans pre-verification utterances and replaces any leak with a safe refusal, logged as `guard_blocked_disclosure`.

## Consequences

- **Positive**: one LLM hop per spoken turn fits the latency budget (configured p50 TTFB on LLM turns 357.40 ms including code overhead). Deterministic guards make the eval assertions meaningful (S06 fail-twice, S08 adversarial leak blocked, S22 retry replay, S11/S23 stop-after-escalation). Fewer moving parts; one process; tools reusable from the WebSocket server and the scenario runner.
- **Negative**: one context/prompt must cover negotiation and objection handling; there is no specialist supervisor prompt. If dispute complexity grows, we will need either a richer tool set or a separate model call — the state machine boundary makes that a local change.
- **Reversibility**: high. Tool schemas and the state machine stay the same if a phase is later split into a sub-agent; only the brain call inside `prepare_turn` changes. No data migration.

## Alternatives rejected

1. **Multi-agent (verifier / negotiator / supervisor)** — adds at least one LLM hop per turn, multiplying TTFB beyond the bar, and moves hard rules into prompts where they can be talked out of. The deterministic supervisor role is already served by the output guard + tool preconditions at zero latency cost.
2. **Single prompt-only LLM with no tools/state machine** — smallest code, but disclosure rules depend on the model obeying the prompt; no auditable promise/link records; no idempotency; assertions would be probabilistic.
3. **Fixed IVR menu** — deterministic and fast, but no negotiation, no code-switching, no dispute handling; not the product being demonstrated.
