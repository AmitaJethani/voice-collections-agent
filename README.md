# Voice Collections Agent — bilingual (EN + AR), streaming, measured

A portfolio-grade showcase of a **single real-time voice agent** that runs an overdue-payment collection call in English and Arabic. Everything here runs locally with **no paid API keys**: providers default to deterministic `simulate` adapters; adapters for Deepgram / OpenAI-compatible / ElevenLabs / Cartesia read env keys and are **NOT TESTED**.

> **Applicability boundary.** This is a showcase / proof-of-concept for one call flow (verification, disclosure, payment link, promise-to-pay, escalation) at demo scale. It is not a production dialer: no telephony trunk, no persistence of consent records, no real ASR/TTS/LLM integration tested, no load test beyond 50 simulated calls on one process. See "What is measured vs configured vs NOT TESTED".

## Problem statement

Collecting an overdue debt by phone has three hard constraints:

1. **Never disclose account details before verification** (2 facts: last 4 of ID + birth year; 2 failures → polite close).
2. **Promise-to-pay policy is fixed**: date ≤ 14 days out, amount ≥ 20% of outstanding unless the account carries a supervisor flag; a refused promise must not be recorded.
3. **It must feel like a conversation**: the caller interrupts, switches between English and Arabic, disputes the debt, or asks for a human. The response must start fast — the bar for the demo is **~350 ms TTFB** (time to first audio byte after the caller stops speaking), not time to a full answer.

The agent is **one agent, four tools, one state machine**. Hard rules live in code (state machine, tool preconditions, output guard), not in the LLM prompt.

## Three run commands

```bash
python -m voiceagent eval                 # all 25 scenarios -> reports/eval-scorecard.md   (25/25 pass)
python -m voiceagent bench --n 50         # configured + local latency -> reports/latency.md + per-call JSON
python -m voiceagent call --scenario S01_happy_path   # one simulated call: transcript + waterfall
```

Also: `python -m voiceagent cost` (template lever → `reports/cost.md`), `python -m voiceagent serve` (WebSocket `/ws/call`, 8 kHz PCM16 20 ms frames), `pytest -q` (46 tests), `python scripts/smoke_ws.py` and `python scripts/smoke_ws.py --barge-in` (loopback WS smoke tests), `python scripts/cross_check.py` (repo self-audit: code ↔ evals ↔ reports ↔ docs).

Requirements: Python 3.11+ and `pip install -r requirements.txt` (pytest, PyYAML, numpy, websockets, aiohttp). No secrets, synthetic data only.

## Architecture

```
              caller audio (8 kHz mono PCM16, 20 ms = 320-byte frames)
  ┌──────────────┐   ┌─────────┐   ┌──────────┐   ┌──────────────────────────────┐   ┌─────────┐
  │ WS /ws/call  │──▶│  VAD +  │──▶│   ASR    │──▶│ CollectionsAgent (one agent) │──▶│   TTS   │──▶ frames
  │ server.py    │   │ endptr  │   │ adapter  │   │  state machine + brain +     │   │ adapter │
  └──────────────┘   └─────────┘   └──────────┘   │  output guard + policy       │   └─────────┘
        ▲        speech onset ──▶ barge-in cancel │  prepare (pure, cancellable) │        │
        │                         (TTS ≤ 1 frame,  │  apply   (tools, SQLite)     │◀───────┘
        └──── JSON events (demo/debug)             └──────────────┬───────────────┘
                                                                   │ 4 validated tools
                                         ┌──────────────┬──────────┴───────┬────────────────────┐
                                         ▼              ▼                  ▼                    ▼
                              send_payment_link  schedule_callback  escalate_to_human  log_promise_to_pay
                                         │              │                  │                    │
                                         └──────────────┴───────┬──────────┴────────────────────┘
                                                                ▼
                                                      data/calls.db (SQLite)
                                       calls · turns · waterfalls · tool_calls · promises · payment_links · callbacks · escalations · events
```

State machine: `opening → verifying → negotiating → (closed | escalated)`.

| State | Behaviour |
|---|---|
| `opening` | Greeting template (bilingual), asks for last 4 of ID + birth year. The prompt contains **no account data** yet. |
| `verifying` | Deterministic fact check. Partial match and mismatch get **one identical** retry template and both count as a failed attempt (RT-01); a matched partial fact is remembered across turns. 2 failures in one call → closing template + log, never verified. Failures persist per account across calls: **3 failures within 24 h lock the account** and close the call as `verification_locked` (even for the correct facts); a successful verification clears the counter (RT-02). Any balance/amount text is replaced by the output guard and logged (`guard_blocked_disclosure`). |
| `negotiating` | Verified only now: the balance + due date enter the LLM context and are spoken. Offer payment link; negotiate promise-to-pay through `log_promise_to_pay` (policy enforced inside the tool; idempotent per call). |
| `escalated` | Dispute or request for a human → `escalate_to_human`, one handoff line, then **all later caller turns are ignored and logged**. |
| `closed` | Closing template with the outcome (`agreement_logged`, `verification_failed`, `verification_locked`, `wrong_number`, `callback_scheduled`, `hostile_terminated`, `no_response`, `no_agreement`). |

Tools (JSON-schema validated, explicit error codes, every call logged with timestamps):

| Tool | Precondition | Errors |
|---|---|---|
| `send_payment_link(account_id, channel?, language?)` | verified | `validation_error`, `account_mismatch`, `not_verified`, `upstream_timeout`; one active link per account with `expires_at` +24 h (reused inside the window) |
| `schedule_callback(account_id, callback_at, reason?)` | verified | same + `callback_in_past`, `callback_too_far` (date > call date + 14 days) |
| `escalate_to_human(reason, account_id?, note?)` | always | `validation_error` |
| `log_promise_to_pay(account_id, date, amount_cents)` | verified + policy + one open promise per account | `validation_error`, `policy_rejected` (`ptp_date_beyond_14_days`, `ptp_date_beyond_supervisor_cap`, `ptp_amount_below_20pct`, `ptp_amount_exceeds_outstanding`), `open_promise_exists`, `upstream_timeout` |

**Policy assumption (stated, not hidden):** "date ≤ 14 days, amount ≥ 20% unless supervisor flag" is implemented as: the supervisor flag lifts both guards (never the outstanding-balance ceiling) only up to 60 days from the call date (`SUPERVISOR_MAX_DAYS`, `ptp_date_beyond_supervisor_cap` beyond it), and every override is recorded on the promise row (`promises.supervisor_exception=1`), in the tool result and in the event log.

## Latency — definition and results

**TTFB = `tts_first_audio_sent − vad_end_of_speech`**: time from end-of-utterance (VAD endpoint) to the **first audio byte** of the reply — not the time to finish the answer. Per-turn mono waterfall: `vad_end_of_speech → asr_final → llm_first_token → tts_first_audio_sent`; hops: ASR, LLM TTFT, TTS; TTFB = sum of hops (asserted in tests). Opening greeting has no VAD timestamp and is excluded from stats.

`bench --n 50` runs a mixed call (one wrong-verification reprompt, then verify, balance, link, PTP) 50 times in **two separate modes** that are never merged:

| Metric (ms) | configured p50 | configured p95 | local p50 | local p95 |
|---|---|---|---|---|
| ASR hop | 90.77 | 94.19 | 0.00 | 0.01 |
| LLM TTFT hop (LLM turns, n=200) | 182.15 | 184.75 | 0.91 | 1.23 |
| TTS hop | 82.97 | 101.06 | 1.82 | 2.70 |
| **TTFB all turns (n=250)** | **355.30** | **375.32** | **2.28** | **3.70** |
| TTFB LLM turns (n=200) | 356.05 | 377.33 | 2.57 | 3.98 |
| TTFB zero-LLM template turns (n=50) | 174.50 | 185.79 | 1.95 | 2.61 |

- **configured** = configured inputs (asr 90 ms, llm_first_token 180 ms, tts 80 ms) **plus our code's overhead**. It shows the budget arithmetic against the 350 ms bar: configured p50 on an LLM turn is 356.05 ms. It is **not** a measurement of any real provider.
- **local** = no sleeps; measures this codebase's own cost per turn (state machine, prompt/token counting, guard, SQLite writes, first TTS frame synthesis). ~2.3 ms p50.
- Full tables, per-call JSON (`reports/latency/<mode>/call-XX.json`) and notes: `reports/latency.md`.

## Eval — 25/25

`evals/scenarios.yaml` has 25 scenarios (happy path, policy boundary, out-of-policy date/amount, supervisor exception, verification fail ×2, retry then pass, balance pre-verification with an adversarial LLM leak blocked by the guard, silence timeout, wrong number, dispute→handoff, hostile caller, Arabic-only, EN→AR and AR→EN code-switch, repeated question, noisy line, barge-in during speech, barge-in during LLM generation, two tool-failure paths, idempotent PTP retry, human requested pre-verification, partial verification across turns, policy refusal then transfer). Each asserts against the call result and SQLite rows.

Result: **25/25 passed** (zero failures). Full table + limits: `reports/eval-scorecard.md`. These runs use `simulate` providers: they test our state machine, tool validation, policy guardrail, output guard, idempotency and barge-in cancellation — not ASR accuracy or LLM quality.

## Cost — the one measured lever (template short-circuit)

Templates: **greeting, verification prompt, link confirmation, closing** are spoken from localized templates with **no LLM call**. Same code run with the lever OFF (LLM generates those lines) vs ON, over all 25 scenarios. Token counts are measured on our own prompt/completion text with an approximate tokenizer; prices are **illustrative** placeholders (`voiceagent/config.py:PriceTable`).

| Per call (avg over 25 scenarios) | Before (lever OFF) | After (lever ON) | Saved |
|---|---|---|---|
| Total LLM tokens | 7,256.8 | 3,959.4 | **3,297.4 (45.4%)** |
| LLM calls | 4.04 | 2.88 | 1.16 |
| LLM cost (USD, illustrative) | $0.001178 | $0.000638 | $0.000540 |
| Total cost incl. illustrative ASR/TTS (USD) | $0.021884 | $0.021344 | $0.000540 (2.5%) |

Savings by template kind over 25 calls: greeting 29,986 tokens, verification_prompt 3,737, link_confirmation 25,715, closing 69,664 (total 129,102). Under the illustrative prices TTS dominates total cost, so the lever is an LLM-token saving, not a total-cost headline. Details and limits: `reports/cost.md`.

## What is measured vs configured vs NOT TESTED

| Claim | Status |
|---|---|
| Every waterfall timestamp, hop delta, TTFB, p50/p95 in `reports/latency.md` | **Measured** by our code (mono clock; single process) |
| SQLite rows per call (turns, waterfalls, tool_calls, promises, events) | **Measured** |
| Eval 25/25, barge-in cancellation ≤ 1 frame, idempotent PTP, policy guardrail | **Measured** in `simulate` mode (`pytest` 46 passed, `eval` 25/25) |
| Token counts / cost lever before-after | **Measured** on our own text (approximate tokenizer); prices **ILLUSTRATIVE** |
| Configured latency figures (asr 90, llm 180, tts 80 ms) | **Configured inputs**, not measurements |
| Arabic audio quality, ASR accuracy | **NOT TESTED** (scripted text, keyword NLU) |
| Real Deepgram / OpenAI-compatible / ElevenLabs / Cartesia behavior, latency, billing | **NOT TESTED** (thin adapters, need env keys) |
| Telephony audio, jitter, echo, VAD tuning on real calls | **NOT TESTED** |
| Load beyond 50 concurrent-scheduled simulated calls | **NOT TESTED** |

## Compliance and safety (read before any real use)

- **Synthetic data only.** Accounts (`ACC-1001..1003`), names, balances, links (`pay.example.test`) are fabricated. Do not put real customer data in this repo or its SQLite file.
- **Recording consent.** The greeting template says the call may be recorded; a real deployment needs a jurisdiction-specific consent flow and retention policy — this repo only demonstrates the disclosure line, not the legal mechanism.
- **PII.** `data/calls.db` stores full transcripts. In production transcripts are PII: encrypt at rest, minimise retention, restrict access. Not implemented here.
- **UAE debt-collection conduct.** Rules on collections communications (e.g. permitted hours, frequency, conduct, language, harassment) are a legal question. This repo does **not** assert compliance with any UAE rule; flag the script, calling windows and escalation rules for **qualified legal review** before any live use.
- The agent is deliberately conservative: no disclosure before verification, no promise outside policy, escalation on dispute or request for a human, calm handling of hostility, polite termination.

## Design decisions

- `docs/adr/ADR-001-single-agent-and-tools.md` — one agent + 4 tools vs multi-agent.
- `docs/adr/ADR-002-streaming-and-barge-in.md` — frame streaming, barge-in cancellation, prepare/apply split.
- `docs/adr/ADR-003-template-short-circuit.md` — templates for 4 deterministic turns; measured lever.
- `docs/measurement.md` — clocks, definitions, how to reproduce, what a real measurement would need.
- `docs/SYSTEM-DESIGN-REVIEW.md` — the system-design review: what breaks at scale and the scaled design (stateful process, SQLite single writer, missing deadlines, auth, observability).
- `docs/FOLLOW-UPS.md` — every open follow-up path after the red-team fixes: 26 items in four groups (product decisions for P V, code-ready offers, system-design backlog SD-01..SD-12, validation gaps).
- `docs/RED-TEAM-REVIEW.md` — caller-side attack paths: verification oracle, unverified dispute/wrong-number, 2099 callback, supervisor-flag loophole, promise stacking, link expiry, output guard (RT-01..RT-09; RT-01/RT-02/RT-03/RT-05..RT-09 fixed and pinned to the secure behaviour, RT-04 PARTIAL — claim recorded for review, auto-suppression threshold awaits P V).
- `docs/demo-script.md` — 6-minute walkthrough and talking points.

## Repo layout

```
voiceagent/
  agent.py        state machine, prepare/apply split, guardrail dispatch
  brain.py        simulate LLM (bilingual NLU + replies), slots, leak detection
  tools.py        4 tools, JSON-schema validation, error codes, logging
  policy.py       14-day / 20% PTP guardrail
  pipeline.py     streaming speak / barge-in cancellation / abortable LLM turn
  server.py       WebSocket /ws/call (8 kHz PCM16, 20 ms frames) + VAD loop
  vad.py          energy VAD + end-of-utterance endpointing
  providers.py    simulate adapters + real skeletons (NOT TESTED)
  latency.py      waterfall math, p50/p95, transcript/waterfall formatting
  storage.py      SQLite schema + idempotent promise/link inserts
  engine.py       dialogue + barge-in call runners
  bench.py evalrun.py cost.py cli.py
evals/scenarios.yaml    25 scenarios
tests/                  46 tests (state machine, policy, barge-in, idempotent PTP, latency math, red-team)
reports/                eval-scorecard.md · latency.md · cost.md · demo-S01_happy_path.md · latency/<mode>/call-XX.json
docs/                   ADR-001..003 · measurement.md · demo-script.md · SYSTEM-DESIGN-REVIEW.md · RED-TEAM-REVIEW.md · FOLLOW-UPS.md
scripts/smoke_ws.py     loopback WebSocket smoke test (normal + --barge-in)
scripts/redteam_probe.py  checks RT-01..RT-09 against their declared state (8 FIXED, RT-04 PARTIAL; exit 0 = probe matches the doc)
scripts/cross_check.py  repo self-audit: code ↔ evals ↔ reports ↔ docs (104 checks)
```

## What to revisit first

0. **Caller-side weaknesses** — `docs/RED-TEAM-REVIEW.md`: RT-01, RT-02, RT-03 and RT-05..RT-09 are **fixed** (single retry line + 24 h lockout; unverified escalations marked `verified=0`; 14-day callback cap; 60-day supervisor cap with `supervisor_exception` on the promise row; one open promise per account; `expires_at` +24 h link reused per account; output guard catches spelled-out amounts and due dates). **RT-04 is PARTIAL**: a wrong-number claim is recorded in `wrong_number_claims(status='pending_review')` for human review and the closing line says so, but the auto-suppression threshold (one claim vs N vs second-call confirmation) is P V's product decision. Also for P V: CRM handling of `verified=0` escalations, a per-promise supervisor reviewer/expiry workflow, and payment-page expiry/amount enforcement (outside the repo).
The full list of open follow-up paths (26 items across product decisions, code offers, the system-design backlog and validation gaps) is in `docs/FOLLOW-UPS.md`.

1. **Real-provider latency + Arabic ASR accuracy** — the configured p50 (356.05 ms) sits *just above* the 350 ms bar by construction (90+180+80 = 350 plus ~6 ms code overhead/concurrency jitter); only a real provider measurement can say whether the bar is met, and Arabic ASR quality is assumed nowhere tested. Measure with the real adapters before anything else.
2. **Second LLM hop / streaming tokens** — the design folds interpretation and reply into one LLM call per turn; if the real provider streams tokens, first-token time can be captured at token granularity rather than at completion.
3. **VAD / endpoint tuning on telephony audio** — 500 ms silence endpoint and a fixed RMS threshold are placeholders.
4. **Template coverage** — extending templates to policy refusals would be easy, but I kept the lever strictly to the 4 named templates so the cost measurement matches the brief.
