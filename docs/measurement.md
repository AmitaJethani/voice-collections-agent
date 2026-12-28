# Measurement

Everything in `reports/` is produced by code in this repo. This file defines what each number means, how to reproduce it, and what a real-provider measurement would still need.

## Clocks and timestamps

- One **mono clock** per call: `time.time()` wall-clock floats in the runner (and `time.monotonic()` inside `CallPipeline` for barge-in bookkeeping). All deltas are within a single process, so no clock skew across machines.
- Waterfall timestamps per agent turn (stored in `waterfalls` table and in `CallResult.waterfalls`):
  - `vad_end_of_speech` — the instant endpointing fires (scripted start of the simulated caller turn; in the WS server: VAD `speech_end` after 500 ms silence).
  - `asr_final` — after the ASR provider returns the transcript.
  - `llm_first_token` — when the brain's reply becomes available (for template-only turns: equal to `asr_final`).
  - `tts_first_audio_sent` — when the first 20 ms TTS frame is sent/yielded.
- **TTFB (turn)** = `tts_first_audio_sent − vad_end_of_speech` = ASR hop + LLM hop + TTS hop. This is time to **first audio byte**, not the time to a full answer. Tests assert the identity `ttfb == asr + llm + tts` (within float tolerance).
- The opening greeting has no caller VAD event; it is excluded from latency statistics (recorded as a turn only).

## Two separate bench modes (`bench --n 50`)

| Mode | What sleeps | What the numbers mean | Never do |
|---|---|---|---|
| `configured` | ASR 90 ms, LLM first token 180 ms, TTS first audio 80 ms (inputs from the brief) | Configured hop budget **+ this code's overhead** (prompt build, token count, guard, SQLite, numpy frame synth, concurrency jitter). Shows whether the arithmetic fits the 350 ms bar. | Present it as a real provider measurement. |
| `local` | nothing | Cost of our own code with `simulate` providers (Python + SQLite + numpy). | Present it as production latency. |

The two modes are written to separate report sections and separate folders: `reports/latency/configured/call-XX.json` and `reports/latency/local/call-XX.json` (plus `summary.json` per mode with every turn row).

Benchmark scenario (`bench.py:_bench_scenario`): a mixed call — one wrong verification attempt (a zero-LLM template turn), then verify → balance → link → PTP (four LLM-call turns). 5 caller turns × 50 calls = 250 turns per mode (200 LLM, 50 template). Each benchmark call gets its own throwaway SQLite file (and each eval/cost scenario clears the account's verification-attempt state and open promises between runs), because the per-account 24 h verification lockout (RT-02) and the one-open-promise-per-account rule (RT-07) persist across calls and would otherwise change later scenarios' outcomes.

Percentiles: linear interpolation (same convention as numpy): `rank = q/100 * (n−1)`.

## Reproduce

```bash
python -m voiceagent eval                  # 25 scenarios -> reports/eval-scorecard.md (exit 1 if any fail)
python -m voiceagent bench --n 50          # both modes -> reports/latency.md + reports/latency/<mode>/call-XX.json (9 s)
python -m voiceagent cost                  # lever ON/OFF over 25 scenarios -> reports/cost.md
python -m voiceagent call --scenario S01_happy_path   # transcript + waterfall -> reports/demo-S01_happy_path.md
pytest -q                                  # 46 tests
python scripts/smoke_ws.py                 # loopback WS /ws/call smoke test
python scripts/smoke_ws.py --barge-in      # same, caller talks over the greeting (realtime pacing)
python scripts/cross_check.py              # repo self-audit: code <-> evals <-> reports <-> docs
```

## SQLite schema (`data/calls.db`)

| Table | Key columns |
|---|---|
| `calls` | call_id, scenario, mode, account_id, started_at, ended_at, outcome, verified, language, llm_input_tokens, llm_output_tokens, llm_calls, template_turns, tts_chars, duration_s |
| `turns` | call_id, turn_index, role (caller/agent/system), text, ts, template, language, ignored |
| `waterfalls` | call_id, turn_index, vad_end_of_speech, asr_final, llm_first_token, tts_first_audio_sent, template, barge_in |
| `tool_calls` | call_id, seq, ts, name, args_json, ok, error_code, result_json, latency_ms |
| `promises` | **call_id PRIMARY KEY** (idempotent per call), account_id, date_iso, amount_cents, created_at, supervisor_exception (RT-06), status (`open`; one open promise per account, RT-07) |
| `payment_links` | call_id PRIMARY KEY, link, channel, language, created_at, expires_at (epoch +24 h, RT-08; one active link per account) |
| `callbacks`, `escalations` | autoincrement ids with call_id, account_id, details, created_at; `escalations.verified` records the caller's verification state (RT-03) |
| `wrong_number_claims` | id, account_id, call_id, claimed_at, status (`pending_review`; RT-04 — review lead, no auto-suppression) |
| `events` | call_id, ts, kind (verified, verification_failed_attempt, guard_blocked_disclosure, policy_rejected, tool_failed, ptp_logged, ptp_retry, escalated, hostile, silence, closed…), detail |
| `verification_attempts` | **account_id PRIMARY KEY**, fail_count, window_started_at, last_failed_at — cross-call verification lockout (RT-02): 3 failures per account per 24 h, cleared on successful verification |

`waterfalls.template` = 1 when the turn had **no LLM call** (e.g. verification reprompt); tool turns whose confirmation line came from a template still have an LLM call for interpretation and are counted as LLM turns.

## Eval

- `evaluate_assertion` in `evalrun.py` checks the in-memory call result plus DB queries (`promises` count, tool call results) — e.g. `no_balance_before_verification` scans every agent utterance before the verification turn for account-balance tokens, currency+number patterns and "balance … digits" phrasing.
- Barge-in scenarios run through `CallPipeline` (real TTS frame generation and generation-counter cancellation), not through the dialogue runner.
- The simulated LLM (`SimulateBrain`) is deterministic keyword/slot based; fail modes are injected explicitly in YAML (`faults.brain_leak_before_verification`, `faults.tool_fail`, `faults.duplicate_tool_call`, `slow_llm`, `barge_in`).

## Cost measurement

- Token counts: `tokenizer.count_tokens` = regex word/punctuation pieces × 1.3, applied identically before/after. No BPE tokenizer is installed; absolute counts are approximate, the before/after delta is like-for-like.
- Prices: `voiceagent/config.py:PriceTable`, labelled **ILLUSTRATIVE** (edit before use). ASR/TTS costs use the simulate TTS length model (`frames_for_text`) for audio duration — a modelled input, not a measurement; the lever's saving is LLM tokens and calls only.
- Per-kind savings: each lever-OFF turn records `compose_kind` (which template the LLM was asked to generate) and its token usage; grouped in `reports/cost.md`.

## What a real measurement would still need

1. Real provider adapters configured (`ASR_PROVIDER=deepgram`, `LLM_PROVIDER=openai`, `TTS_PROVIDER=elevenlabs|cartesia` with env keys) — currently **NOT TESTED**.
2. Telephony-grade capture: real 8 kHz call audio, network jitter, echo, endpoint tuning; the 500 ms silence window and RMS threshold are placeholders.
3. Per-hop timing inside real providers (first-token timestamps from streaming APIs, not full-response latency as the skeletons use).
4. Load testing across processes/hosts (the 50-call bench is one process, configured mode at concurrency 10 only to shorten wall time).
5. Arabic ASR word error rate on real speakers — **NOT TESTED**; `simulate` NLU is keyword-based.
