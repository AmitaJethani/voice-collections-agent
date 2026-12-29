Voice Collections Agent
A real-time voice agent that handles an overdue-payment collection call from start to finish: greet the caller, verify who they are, share the balance only after verification, offer a payment link, negotiate a promise-to-pay, and hand off to a human if things go sideways.

It runs completely offline on your laptop. No paid API keys. The ASR / LLM / TTS parts sit behind simulate adapters by default, so everything works out of the box. I've also written thin adapters for Deepgram / OpenAI-compatible / ElevenLabs / Cartesia. They just read env keys if you ever plug real services in, but I have not tested those adapters.

Why I built this
A collections call has rules that are easy to get wrong, and I wanted the rules enforced by code, not by hoping the LLM behaves:

No account details before verification. The caller has to give two facts: last 4 digits of their ID and their birth year. Two failed attempts and the call closes politely. Three failed attempts across calls within 24 hours locks the account, even if the right facts come in on the next call.
Promise-to-pay policy is fixed. Date can be at most 14 days out, amount at least 20% of the outstanding balance, unless the account has a supervisor flag, which lifts those two limits (never the outstanding-balance ceiling) up to 60 days from the call date. Every override gets stamped on the promise row. A refused promise is never recorded.
It should feel like a conversation. People interrupt mid-sentence, switch languages, dispute the debt, or ask for a human. And the reply has to start fast. My target for this demo was roughly 350 ms from the caller stopping to the first audio byte going back.
So the design is deliberately boring: one agent, four tools, one state machine. All the hard rules live in the state machine, tool preconditions and an output guard, not in the LLM prompt. The LLM only ever gets account data after verification, and even if it tries to leak a balance early, the guard scrubs the text and logs it.

One honest scope note: this is a proof-of-concept for a single call flow at demo scale. It is not a production dialer: no telephony trunk, no consent-record persistence, no real ASR/TTS/LLM wired up, and no load testing beyond 50 simulated calls in one process.

Quick start
Python 3.11+ and:

pip install -r requirements.txt
Copy
Then:

python -m voiceagent eval                                # run all 25 scenarios -> reports/eval-scorecard.md
python -m voiceagent bench --n 50                        # latency report -> reports/latency.md + per-call JSON
python -m voiceagent call --scenario S01_happy_path      # watch one call: transcript + latency waterfall
python -m voiceagent cost                                # template short-circuit lever -> reports/cost.md
python -m voiceagent serve                               # WebSocket server on /ws/call
pytest -q                                                # 46 tests
python scripts/smoke_ws.py [--barge-in]                  # loopback WebSocket smoke test
python scripts/cross_check.py                            # repo self-audit (code vs evals vs reports vs docs)
Copy
No secrets anywhere, and all data is synthetic (ACC-1001..1003, fake balances, pay.example.test links).

How a call flows
              caller audio (8 kHz mono PCM16, 20 ms = 320-byte frames)
  WS /ws/call ──▶ VAD + endpointing ──▶ ASR ──▶ CollectionsAgent ──▶ TTS ──▶ frames back
                                              state machine + brain
                                              output guard + policy
                                              prepare (pure, cancellable)
                                              apply   (tools, SQLite)
Copy
The agent walks through opening → verifying → negotiating → (closed | escalated):

opening: greets, mentions the call may be recorded, asks for the two verification facts. The prompt holds no account data at this point.
verifying: a deterministic fact check, not an LLM guess. A partial match and a full mismatch get the same one retry line and both count as a failed attempt. Two failures in one call → closing template, never verified. Failures also persist per account across calls (3 within 24 h → locked). If the model ever tries to speak a balance or amount here, the output guard replaces the text and logs guard_blocked_disclosure.
negotiating: only now does the balance and due date enter the LLM context and get spoken. Offer the payment link, negotiate the promise through log_promise_to_pay, which enforces the policy inside the tool itself.
escalated: a dispute or "get me a human" triggers escalate_to_human, one handoff line, and every caller turn after that is ignored and logged.
closed: closing template with the outcome (agreement logged, verification failed/locked, wrong number, callback scheduled, hostile terminated, no agreement).
Four tools, JSON-schema validated, explicit error codes, every call logged with timestamps:

Tool	Needs verification	Main errors
send_payment_link	yes	not_verified, account_mismatch, upstream_timeout; one active link per account, expires in 24 h and gets reused within the window
schedule_callback	yes	plus callback_in_past, callback_too_far (> 14 days out)
log_promise_to_pay	yes + policy	policy_rejected (date beyond 14 days / beyond supervisor cap / amount under 20% / over outstanding), open_promise_exists, idempotent per call
escalate_to_human	no	validation_error
On the supervisor flag, I made a judgement call and I'm stating it plainly rather than hiding it: the flag lifts the 14-day and 20% guards (never the outstanding ceiling) only up to 60 days from the call date, and every use of it is recorded on the promise row (supervisor_exception=1), in the tool result and in the event log. Whether that's the right product behaviour is a decision for whoever owns this, not something I wanted to silently assume.

Latency: what the number actually means
TTFB here = from VAD end-of-speech to the first audio byte of the reply, not to a finished answer. Each turn records a waterfall (vad_end_of_speech → asr_final → llm_first_token → tts_first_audio_sent) and TTFB is the sum of the hops, and there's a test asserting that, so the math can't drift.

bench --n 50 runs a mixed call (one wrong-verification reprompt, then verify, balance, link, PTP) 50 times in two modes that I never merge:

Metric (ms)	configured p50	configured p95	local p50	local p95
ASR hop	90.77	94.19	0.00	0.01
LLM TTFT hop (LLM turns, n=200)	182.15	184.75	0.91	1.23
TTS hop	82.97	101.06	1.82	2.70
TTFB all turns (n=250)	355.30	375.32	2.28	3.70
configured = my configured provider inputs (ASR 90 ms, LLM first token 180 ms, TTS 80 ms) plus whatever my own code adds on top. This is budget arithmetic against the 350 ms bar, and honestly, it comes out at 356 ms on an LLM turn, which is technically over the bar by construction (350 + ~6 ms of code overhead). Only a real provider measurement can say whether the bar is actually met. This is not a measurement of any real provider.
local = no sleeps at all; it measures what my own code costs per turn (state machine, prompt/token counting, guard, SQLite writes, first TTS frame). About 2.3 ms p50. That's the part I control.
Full tables and per-call JSON are in reports/latency.md and reports/latency/<mode>/call-XX.json.

Eval: 25/25
evals/scenarios.yaml has 25 scenarios: happy path, policy boundaries, out-of-policy date and amount, supervisor exception, verification failure and lockout, retry-then-pass, balance demanded before verification with an adversarial leak attempt, silence timeout, wrong number, dispute → handoff, hostile caller, language switching mid-call, repeated question, noisy line, barge-in during speech and during LLM generation, tool failures, idempotent PTP retry, and more. Each one asserts against the call result and the SQLite rows.

Result: 25/25 passed, pytest -q gives 46 passed.

To be clear about what that proves and what it doesn't: these runs use simulate providers, so they test my state machine, tool validation, policy guard, output guard, idempotency and barge-in cancellation. They say nothing about ASR accuracy or how good the LLM actually sounds.

Cost: the one lever I actually measured
Greeting, verification prompt, link confirmation and closing are spoken from localized templates with no LLM call at all. I ran all 25 scenarios with that lever off vs on and counted tokens on my own prompt/completion text (approximate tokenizer; prices in voiceagent/config.py:PriceTable are illustrative placeholders, not real quotes):

Per call (avg over 25 scenarios)	Lever off	Lever on	Saved
Total LLM tokens	7,256.8	3,959.4	3,297.4 (45.4%)
LLM calls	4.04	2.88	1.16
LLM cost (illustrative)	$0.001178	$0.000638	$0.000540
I kept the lever strictly to those 4 templates on purpose: extending it to policy refusals would be easy, but then the measured number wouldn't match what I set out to measure. Also worth noting: at these illustrative prices TTS dominates the total, so this is an LLM-token saving, not a total-cost headline.

What's measured vs what isn't
I'd rather put this table up front than have you find out the hard way:

Claim	Status
Waterfall timestamps, hop deltas, TTFB, p50/p95	Measured by my code (mono clock, single process)
SQLite rows per call (turns, waterfalls, tool_calls, promises, events)	Measured
Eval 25/25, barge-in ≤ 1 frame, idempotent PTP, policy guard	Measured in simulate mode
Token counts / cost lever	Measured on my own text; prices are illustrative
Configured latency inputs (90/180/80 ms)	Configured, not measured
Arabic audio quality, ASR accuracy	Not tested. The agent handles Arabic as scripted text and the NLU is keyword-based; I have not tested real Arabic speech in or out
Real Deepgram / OpenAI / ElevenLabs / Cartesia behaviour and billing	Not tested (adapters exist, keys needed)
Telephony audio, jitter, echo, VAD tuning on real calls	Not tested
Load beyond 50 simulated calls in one process	Not tested
If you ever take this anywhere near real use
Synthetic data only. Don't put real customer data in this repo or in data/calls.db.
Recording consent. The greeting says the call may be recorded; a real deployment needs a jurisdiction-specific consent flow and retention policy. The line in the template is not the legal mechanism.
PII. The SQLite file stores full transcripts. In production those are PII: encrypt at rest, minimise retention, restrict access. None of that is implemented here.
UAE debt-collection conduct. Rules around collections calls (permitted hours, frequency, language, harassment) are a legal question. This repo does not claim compliance with anything; the script, calling windows and escalation rules need proper legal review before any live use.
The agent itself is deliberately conservative: no disclosure before verification, no promise outside policy, escalate on dispute or human request, stay calm with hostile callers, terminate politely.

Design decisions
I wrote these down while they were fresh rather than reverse-engineering them later:

docs/adr/ADR-001-single-agent-and-tools.md: one agent + 4 tools instead of a multi-agent setup.
docs/adr/ADR-002-streaming-and-barge-in.md: frame streaming, barge-in cancellation, the prepare/apply split.
docs/adr/ADR-003-template-short-circuit.md: templates for the 4 deterministic turns; the measured cost lever.
docs/measurement.md: clocks, definitions, how to reproduce the numbers, and what a real measurement would need.
docs/SYSTEM-DESIGN-REVIEW.md: what breaks at scale and the scaled design (stateful process, single SQLite writer, deadline handling, auth, observability).
docs/RED-TEAM-REVIEW.md: caller-side attack paths I probed (verification oracle, unverified dispute, far-future callback, supervisor-flag loophole, promise stacking, link expiry, output guard bypasses). RT-01/02/03/05–09 are fixed and pinned to the secure behaviour by tests; RT-04 is partial: a wrong-number claim gets recorded for human review, but the auto-suppression threshold (one claim vs N claims vs confirm on a second call) is a product call I've left open.
docs/FOLLOW-UPS.md: the full open-items list after the red-team pass (26 items: product decisions, code-ready offers, system-design backlog, validation gaps).
docs/demo-script.md: a 6-minute walkthrough with talking points.
Repo layout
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
tests/                  46 tests
reports/                eval-scorecard.md · latency.md · cost.md · demo-S01_happy_path.md · latency/<mode>/call-XX.json
docs/                   ADR-001..003 · measurement.md · demo-script.md · SYSTEM-DESIGN-REVIEW.md · RED-TEAM-REVIEW.md · FOLLOW-UPS.md
scripts/                smoke_ws.py · redteam_probe.py · cross_check.py
Copy
Where I'd go next
Real-provider latency and Arabic ASR. The configured p50 sits just above the 350 ms bar by construction, so only plugging real providers in can settle it, and Arabic speech quality is completely untested. That's the first thing I'd measure.
Streaming tokens. The design folds interpretation and reply into one LLM call per turn; if a real provider streams, first-token time can be captured at token granularity instead of at completion.
VAD tuning on telephony audio. The 500 ms silence endpoint and fixed RMS threshold are placeholders.
Template coverage. It's easy to extend to policy refusals; I held back so the cost measurement matches the brief.
