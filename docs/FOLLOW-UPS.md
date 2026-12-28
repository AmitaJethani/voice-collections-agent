# Follow-up paths — open items register

Status: 2026-12-28, repo `ba0345a` (voice collections agent).
Companion documents: `docs/RED-TEAM-REVIEW.md` (RT-01..RT-09), `docs/SYSTEM-DESIGN-REVIEW.md` (SD-01..SD-12), README "What to revisit first" and "What is measured vs configured vs NOT TESTED".

**26 open follow-up paths in four groups.** Group A needs a decision from you; group B is code I can write on your word; group C is the production backlog from the system-design review; group D is validation that needs API keys, real audio, or a larger run. #8 is the code for #1's rule and #9 is the first step of #3 — they are counted separately because one is a decision and the other is code.

| Group | # | Count | Whose move |
|---|---|---|---|
| A. Product decisions for P V | #1–#7 | 7 | P V |
| B. Code-ready follow-ups offered | #8–#9 | 2 | me, on your word |
| C. System-design backlog (SD-01..SD-12) | #10–#21 | 12 | me, when production is the goal |
| D. Validation gaps (NOT TESTED) | #22–#26 | 5 | me, needs keys or audio |
| **Total** | | **26** | |

The "Rough size" column is an implementation-size label (S = a small change, M = a day or two of work, L = a multi-day redesign), not an estimate in hours.

---

## A. Product decisions for P V — 7

From `docs/RED-TEAM-REVIEW.md` → "What remains for P V (product decisions)".

| # | Path | Source | What is open | Next move | Rough size |
|---|---|---|---|---|---|
| 1 | **Wrong-number suppression threshold** | RT-04, `docs/RED-TEAM-REVIEW.md` | One unverified "wrong number" claim writes a `wrong_number_claims` row (`status='pending_review'`) and suppresses nothing. Decide what turns a claim into suppression: one claim, N claims, or a second-call confirmation — and whether a verified caller's claim counts differently. | Your rule → then #8 | S |
| 2 | **CRM handling of `verified=0` escalations** | RT-03 | Escalation before verification is intended (S23) and the row now records the caller's verification state. Decide whether an unverified dispute/human request may change account state downstream or must be re-verified by the human first. | Needs the CRM/dialer contract; no code change here | — |
| 3 | **Supervisor exception as a reviewed decision** | RT-06 | The flag is still an account-level boolean, now capped at 60 days and persisted on the promise row (`promises.supervisor_exception=1`). Decide whether a per-promise reviewer, reason and expiry workflow is required. | First code step is #9 | S/M |
| 4 | **Renegotiation path for an open promise** | RT-07 | A second open promise on the same account is rejected rather than silently replacing the first, and `promises.status` stays `open` forever — there is no paid/expired transition, so an account that once promised can never give another promise in the same database. Decide what closes a promise and whether a human-reviewed amend/supersede flow is needed. | Your rule on what closes a promise | M |
| 5 | **Payment-page enforcement** | RT-08 | The repo records `expires_at` (+24 h) and reuses the active link; the external payment page's amount binding, expiry, single use and replay checks are outside this repo — **unknown**. | Needs the payment provider's contract or a test against the page | — |
| 6 | **Callback dedupe / rate** | RT-05 | The 14-day cap is in place; more than one open callback per account is not prevented. Decide whether one open callback per account is the rule. | Optional rule, then a small tool check | S |
| 7 | **Arabic spelled-out numbers in the output guard** | RT-09 | The guard parses English number words and due-date phrases; Arabic spelled-out amounts (words rather than Arabic-Indic digits, which are handled) are not parsed. Only matters once a real LLM adapter is enabled (NOT TESTED). | Add when a real LLM is in front of it | S |

## B. Code-ready follow-ups offered to you — 2

These are the two buttons I offered in chat on 2026-12-28.

| # | Path | Implements | What it would do | Rough size |
|---|---|---|---|---|
| 8 | **Suppress a number after two wrong-number claims** | #1 | On the second claim for an account, write a suppression record and restore a closing line that says the number is being removed; keep the claim log. | S |
| 9 | **Add a reviewer field to supervisor exceptions** | #3 (first step) | Record reviewer, reason and expiry next to `promises.supervisor_exception`; an expired exception stops waiving. | S |

## C. System-design backlog — 12

From `docs/SYSTEM-DESIGN-REVIEW.md` — SD-01..SD-12. Each has evidence, what breaks and the smallest fix there.

| # | Path | Source | What it would do | Rough size |
|---|---|---|---|---|
| 10 | **Call state in process memory** | SD-01 | Checkpoint `{call_id, state, verified, turn_index, language}` after each turn; a reconnect with a signed token resumes from the row. | M |
| 11 | **SQLite single writer, no WAL, sync writes in the event loop** | SD-02 | `PRAGMA journal_mode=WAL; busy_timeout=5000`; writes through an asyncio queue / `to_thread` so audio never blocks on disk. | S |
| 12 | **No provider timeouts, deadlines, retries or circuit breakers** | SD-03 | Per-hop timeouts, a turn-level deadline, and a template fallback line when the deadline is missed. | M |
| 13 | **No admission control, no per-call limits** | SD-04 | Per-node semaphore for concurrent calls, max call duration and max turn count ending with the closing template. | S |
| 14 | **Durability across a tool side effect and the state update** | SD-05 | Write an outbox row (intent + idempotency key) before the tool call and mark it done after; persist a consent row. | M |
| 15 | **Idempotency per call, not per debt** | SD-06 | Unique `(account_id, promised_date)` or a caller-supplied idempotency key. RT-07 now blocks a second open promise per account, so the immediate double-commitment case is closed; the per-debt key is still missing. | S/M |
| 16 | **TTFB excludes the 500 ms end-of-utterance wait** | SD-07 | Report both metrics side by side in `reports/latency.md`, add p99, and tune the endpoint on real audio. | S |
| 17 | **VAD is a fixed energy threshold** | SD-08 | Speech-aware VAD (WebRTC/Silero), minimum voiced duration before barge-in, echo cancellation at the gateway. | M |
| 18 | **No auth or rate limiting on `/ws/call`, sequential account IDs** | SD-09 | Signed one-time per-call token from the dialer, per-caller rate limits, throttled account lookups. | M |
| 19 | **PII at rest is plaintext, no retention** | SD-10 | Encryption at rest, a retention window with a delete job, transcript redaction. | M |
| 20 | **Observability stops at the database** | SD-11 | OpenTelemetry spans from the waterfall timestamps, Prometheus histograms, two alerts (p95 TTFB over budget, tool error rate). | M |
| 21 | **Compliance is flagged, not implemented** | SD-12 | Calling-window and contact-frequency policy module with tests, persisted consent row; legal review stays with a qualified person. | M |

## D. Validation gaps — 5

Everything here is marked **NOT TESTED** in the README.

| # | Path | Source | What it would do | What it needs | Rough size |
|---|---|---|---|---|---|
| 22 | **Real-provider latency + Arabic ASR accuracy** | README revisit 1; NOT TESTED table | Configure the real adapters and measure the 350 ms bar (configured p50 is 356.05 ms, local p50 2.28 ms — both simulate); Arabic ASR accuracy is unknown. | Deepgram / OpenAI-compatible / ElevenLabs / Cartesia keys | M |
| 23 | **Token-level first-token with a streaming LLM** | README revisit 2 | Capture first-token at token granularity instead of at completion, once a streaming provider is in front. | A streaming provider | S |
| 24 | **Telephony audio validation** | README revisit 3; NOT TESTED table | Jitter, echo and VAD tuning on real calls; today the pipeline has only been exercised on 8 kHz synthetic frames. | Real audio / a telco trunk | M |
| 25 | **Load beyond 50 simulated calls** | README NOT TESTED table | A 200-call run would exercise the SD-02/SD-04 claims (bench today is n=50, concurrency 10). | A bigger bench run | S |
| 26 | **Template coverage for policy refusals** | README revisit 4 | Extend the no-LLM template lever beyond the four named templates; the cost measurement was scoped to the four. | Optional cost-lever change | S |

---

## Already closed — not counted

Red-team findings fixed on 2026-12-28 (`a0bb242`, `6fd23c9`, `ba0345a`): RT-01 verification oracle (single retry line), RT-02 cross-call attempt lockout, RT-03 `verified` flag on escalations, RT-05 14-day callback cap, RT-06 60-day supervisor cap with the exception on the promise row, RT-07 one open promise per account, RT-08 link expiry + one active link, RT-09 spelled-out amounts and due dates in the output guard. RT-04 is partial: claim recorded for review, threshold is #1 above.

Verified at this commit: 46 pytest, eval 25/25, cross-check 104/104, red-team probe 9/9 (8 FIXED, 1 PARTIAL), WS smoke OK.
