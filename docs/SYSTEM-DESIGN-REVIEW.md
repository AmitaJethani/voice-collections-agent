# System design review — voice collections agent

Reviewer: Software Architect (draft for the repo owner)
Reviewed at: commit `c2a99ef`, 2026-12-28
Scope: the code in `voiceagent/` and the behaviour it implies under production system-design rules — scalability, availability, durability and consistency, latency, security, observability, cost, compliance.

**How to read this.** This is a prototype review, not a failure list to apologise for. The repo was scoped as a single-process showcase; the design choices below are the ones that hold at that scope and break past it. Each finding names the file and line that shows it, what breaks, the smallest fix, and the design a scaled version would use.

---

## Verdict at a glance

| Area | Verdict | One line |
|---|---|---|
| Functional correctness of one call | **holds** | rules in code, tools validated, 25/25 eval on DB rows |
| Scalability | **breaks** | stateful single process; SQLite single writer |
| Availability / crash recovery | **breaks** | call state is in RAM; no resume, no drain |
| Durability / consistency | **partial** | per-turn rows, no transaction across side effects, per-call idempotency only |
| Latency | **defined, not enforced** | TTFB measured honestly; no per-turn deadline, no fallback |
| Security | **breaks** | no auth on `/ws/call`, sequential account IDs, no rate limit |
| Privacy / compliance | **breaks for real data** | plaintext transcripts, no retention, consent spoken not stored |
| Observability | **partial** | waterfall rows + JSON events; no metrics, tracing or alerts |
| Cost | **holds as a lever** | template short-circuit measured; prices illustrative |

---

## Findings

### SD-01 — Call state lives in process memory

**Evidence.** `voiceagent/agent.py:103–108` holds `language`, `verified`, `outcome`, turn index on the `CollectionsAgent` instance; `voiceagent/server.py:151` creates one agent per WebSocket connection; nothing persists it between turns beyond the transcript rows.

**What breaks.** A load balancer cannot move a live call to another node, and a crash or redeploy mid-call loses verification, language and turn count. Two pods cannot serve the same call. There is no resume after a dropped socket.

**Smallest fix.** Checkpoint `{call_id, state, verified, turn_index, language}` after every turn and let a reconnect with the same signed token resume from the row.

**Scaled design.** Stateless WebSocket nodes; call session in Redis keyed by `call_id`; the dialer issues a one-time signed call token so any node can rehydrate the session.

### SD-02 — SQLite is a single writer and writes are synchronous inside the event loop

**Evidence.** `voiceagent/storage.py:110–111` — one `sqlite3.connect(..., check_same_thread=False)` behind one `threading.Lock`; every `add_turn`, `add_tool_call`, `add_event`, `insert_promise_if_absent` takes the lock; there is no `PRAGMA journal_mode=WAL` and no `busy_timeout` anywhere in the file. Calls from `server.py` / `agent.py` are plain synchronous calls inside `async def` paths.

**What breaks.** Every concurrent call serialises on one lock, and a slow write blocks the event loop that also drives VAD and audio for every other call on the node. Latency tails (p95/p99) will move first, then throughput.

**Smallest fix.** `PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;` and write through a single asyncio queue / `asyncio.to_thread` so the audio loop never blocks on the disk.

**Scaled design.** Append-only turn events to a queue, a writer service that persists to Postgres; read paths never touch the hot path.

### SD-03 — No timeouts, deadlines, retries or circuit breakers on providers

**Evidence.** The real adapters (`voiceagent/providers.py:126–275`) open `aiohttp.ClientSession()` with no explicit timeout — aiohttp's default total timeout (300 s) applies — and there is no retry, no fallback and no per-turn deadline anywhere.

**What breaks.** A hung ASR, LLM or TTS stalls the turn for up to five minutes; the 350 ms budget is advisory only. One unhealthy provider takes the whole call, not one hop.

**Smallest fix.** Per-hop timeouts at roughly 1.5× the configured budget (ASR ≈ 150 ms, LLM first token ≈ 270 ms, TTS ≈ 120 ms), a turn-level deadline, and a template fallback line when the deadline is missed.

**Scaled design.** Per-provider circuit breaker with a secondary provider (e.g. two ASR vendors behind the adapter interface), deadline propagation through the turn, and a budget-miss counter as an SLO metric.

### SD-04 — No admission control, no per-call limits

**Evidence.** No concurrency cap, no max-turn limit, no max call duration in `server.py`, `agent.py` or `config.py`. `bench --n 50` (`voiceagent/bench.py:99`) runs 50 coroutines with sleeps on one process — a timing harness, not a load test.

**What breaks.** Overload becomes an unbounded queue inside one process; there is no defined behaviour when the node is full and no way to stop a stuck call.

**Smallest fix.** A per-node semaphore for concurrent calls, a max call duration (e.g. 6 minutes) and a max turn count (e.g. 25) that ends the call with the closing template.

**Scaled design.** Queue depth and concurrency limits enforced at the ingress (dialer), autoscaling on active calls per node, slow-call eviction.

### SD-05 — Durability and consistency across a tool side effect and the state update

**Evidence.** `voiceagent/agent.py` applies tool effects through `voiceagent/tools.py` and then writes state; there is no transaction spanning the two. Consent is spoken in the greeting template (`voiceagent/prompts.py`) but no consent record is written. `data/calls.db` stores full transcripts.

**What breaks.** A crash between "payment link sent" and "state written" leaves the call and the record inconsistent; a retry after a lost acknowledgment needs a key that survives the process. There is no evidence of consent in the record.

**Smallest fix.** Write an outbox row (intent + idempotency key) before the tool call and mark it done after; add a `consent` row with timestamp to `calls`.

**Scaled design.** Transactional outbox in Postgres with worker delivery; consent as a first-class record with retention metadata.

### SD-06 — Idempotency is per call, not per debt

**Evidence.** `voiceagent/storage.py:182` (`insert_promise_if_absent`) keys on the call; the tool is idempotent per call only.

**What breaks.** A second call for the same account can record a second promise for the same date — a customer who agrees twice appears as two commitments.

**Smallest fix.** A unique index on `(account_id, promised_date)` or a business idempotency key supplied by the caller system.

**Scaled design.** The collections system owns the promise ledger; the agent sends a client-generated idempotency key and the ledger dedupes.

### SD-07 — TTFB excludes the end-of-utterance wait

**Evidence.** `voiceagent/config.py:21` — `ENDPOINT_SILENCE_MS = 500`. TTFB is defined from `vad_end_of_speech`, so the caller waits the endpoint window plus TTFB.

**What breaks.** Not a bug in the number — a definition that a reviewer will probe. The felt latency is `last voiced frame → first audio byte`, which is 500 ms larger by default. Only p50 and p95 are reported; no p99.

**Smallest fix.** Report both metrics side by side in `reports/latency.md` and tune the endpoint (250–300 ms) on real audio; add p99.

**Scaled design.** Predictive endpointing (ASR partials allow an early end-of-turn) rather than a fixed silence window.

### SD-08 — The VAD is a fixed energy threshold

**Evidence.** `voiceagent/vad.py` — `energy_threshold: int = 500` RMS on int16 samples, `start_frames = 2`, `end_silence_ms = 500`; a burst while the agent is speaking cancels the TTS stream.

**What breaks.** On a real phone line, background noise breaks endpointing and a cough or handset click triggers barge-in and cuts the agent mid-sentence. No echo cancellation, noise suppression or jitter buffer exists in this pipeline.

**Smallest fix.** Swap the energy VAD for a speech-aware one (WebRTC VAD / Silero), require a minimum voiced duration before barge-in, and require AEC at the telephony gateway.

**Scaled design.** VAD at the media gateway with codec-aware processing; barge-in confidence scored rather than binary.

### SD-09 — No authentication or authorisation on the WebSocket, no rate limiting

**Evidence.** `voiceagent/server.py:151–154` — the handler checks the path only. `voiceagent/accounts.py:8` — account IDs are sequential (`ACC-1001`, `ACC-1002`, …); there is no throttling anywhere.

**What breaks.** Anyone who can reach `/ws/call` can play a call; account IDs can be enumerated; a caller can retry endlessly. (The server binds `127.0.0.1` by default, which limits this to same-host access but is not an access-control design.)

**Smallest fix.** A one-time signed token per call issued by the dialer (verified on connect, mapped to `call_id` and `account_id`), per-caller rate limits, and throttled account lookups.

**Scaled design.** mTLS between gateway and agent node, per-tenant quotas, audit log of who initiated each call.

### SD-10 — PII at rest is plaintext and has no retention

**Evidence.** `data/calls.db` stores full transcripts; no encryption, no retention job, no redaction (acknowledged in README's compliance section).

**What breaks.** A leak of one file exposes customer names, amounts and conversation text; nothing bounds how long it stays.

**Smallest fix.** Encrypt at rest (SQLCipher or OS-level), a retention window with a delete job, and transcript redaction of account numbers.

**Scaled design.** Tokenised PII, field-level encryption, per-tenant keys, documented retention schedule.

### SD-11 — Observability stops at the database

**Evidence.** Waterfalls and events are rows in `calls.db` plus JSON on the socket (`voiceagent/server.py`); no metrics endpoint, no OpenTelemetry spans, no alerts, no SLOs.

**What breaks.** Nobody can answer "what is our p95 TTFB right now" or "which provider is failing" without opening SQLite on the node.

**Smallest fix.** Emit one OpenTelemetry span per hop using the timestamps the waterfall already records, a Prometheus histogram per hop, and two alerts: p95 TTFB over budget, tool error rate above a threshold.

**Scaled design.** Collector → tracing backend; per-tenant dashboards; error-budget policy for the deadline.

### SD-12 — Compliance is flagged, not implemented

**Evidence.** README compliance section: recording consent is a spoken line only; UAE debt-collection conduct rules are explicitly left for qualified legal review; there is no calling-window or frequency control in code.

**What breaks.** A live deployment would need calling-hour enforcement, contact-frequency limits and a persisted consent record before it could be reviewed.

**Smallest fix.** A policy module for calling windows and contact frequency, with tests; consent persisted as a row (see SD-05). Legal review stays with a qualified person — the repo should keep saying so.

---

## What holds

These are the parts a senior reviewer will respect, and they should be said as plainly as the gaps.

- **Hard rules in code, not in the prompt.** The verification gate, the output guard and the policy guardrail are Python; the leak scenario (S08) passes against an adversarial LLM.
- **Typed tool errors with defined preconditions.** `not_verified`, `policy_rejected`, `upstream_timeout` — each has a tested path.
- **Per-call idempotency, tested.** `S22` proves a retried promise replays without a duplicate row.
- **Eval assertions run against database rows**, not mocks or string matches.
- **A measurement definition that can be argued with.** TTFB is written down, configured and measured are never merged, and the local (`p50 1.4 ms`) number is the one that is fully ours.
- **ADRs for the three decisions that matter** (single agent, barge-in cancellation, template lever).

---

## The scaled design, in one page

```
 dialer / SIP gateway
        │  mTLS + one-time signed call token (call_id, account_id)
        ▼
 ┌──────────────────────────┐     ┌───────────────┐
 │ stateless WS node  (N×)  │◀───▶│  Redis        │  call session: verified, language,
 │  VAD · ASR · LLM · TTS   │     │               │  turn_index, deadline state
 └───────────┬──────────────┘     └───────────────┘
             │ turn events (append-only)
             ▼
      queue (Kafka/SQS) ──▶ writer ──▶ Postgres (transcripts, waterfalls)
                                      │
             ┌────────────────────────┴──────────────┐
             ▼                                        ▼
   tools with outbox + idempotency key        Prometheus / OTel collector
   ──▶ payment, ticketing, escalation         p95 TTFB per hop · tool error rate
                                                alerts: deadline miss, provider down

 per-turn deadline budget: ASR 150 ms · LLM first token 270 ms · TTS 120 ms
 missed → template fallback line, counter incremented, circuit breaker to provider B
```

## How to present this in an interview

1. "This is a single-node prototype; I know exactly where it stops and why."
2. Name the two structural limits first: stateful process and the SQLite writer.
3. State that the 350 ms is a configured budget and the only fully measured number is our own 1.4 ms.
4. Give the scaled design in one breath: stateless nodes, Redis session, event queue to Postgres, outbox for tools, per-turn deadline with fallback, OTel per hop.
5. Then say what you would fix first, in order: timeouts and WAL (cheap), auth token on the socket (cheap), VAD on real audio (expensive).
6. Close with what holds: rules in code, the guard, the 25/25 eval on database rows.

## How this review was done

Read-only inspection of `voiceagent/*.py` (evidence lines cited above), `reports/latency.md`, `reports/eval-scorecard.md`, and the README's measured/configured/not-tested table. No load test was run for this review; the scale claims follow from the code structure (one connection, one lock, in-memory state) and are labelled as such. A load test at, say, 200 concurrent simulated calls on one process would be the first measurement to replace an inference with a number — **not done**.
