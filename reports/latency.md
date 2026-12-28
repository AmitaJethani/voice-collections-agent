# Latency report — voice collections agent (`simulate` providers)

- Scenario: `BENCH_mixed_call` — Benchmark call: template reprompt + verify + balance + link + PTP
- Calls per mode: 50
- Audio format: 8 kHz mono PCM16, 20 ms frames.
- TTFB definition: `tts_first_audio_sent - vad_end_of_speech` (time to FIRST audio byte for a turn — not time to a full answer).
- Waterfall hops: `vad_end_of_speech -> asr_final -> llm_first_token -> tts_first_audio_sent`.
- Per-call JSON: `reports/latency/<mode>/call-XX.json`; full turn rows: `reports/latency/<mode>/summary.json`.
- **The two modes below are reported separately and never merged.**

## `configured` mode

CONFIGURED delays are inputs: asr 90 ms, llm_first_token 180 ms, tts 80 ms. Numbers below = configured hops + our code's own overhead. NOT a measurement of Deepgram, OpenAI or ElevenLabs.

| Metric (ms) | n | p50 | p95 | min | max | mean |
|---|---|---|---|---|---|---|
| ASR hop (vad_end -> asr_final) | 250 | 90.67 | 91.67 | 90.05 | 93.04 | 90.74 |
| LLM TTFT hop (asr_final -> llm_first_token), LLM turns | 200 | 182.46 | 188.85 | 180.82 | 190.24 | 183.57 |
| TTS TTFB hop (llm/asr -> tts_first_audio_sent) | 250 | 82.27 | 88.18 | 80.14 | 93.38 | 82.85 |
| **TTFB total** (vad_end -> tts_first_audio_sent), all turns | 250 | 354.89 | 363.25 | 171.59 | 369.02 | 320.46 |
| TTFB total, LLM turns only | 200 | 356.63 | 364.10 | 352.23 | 369.02 | 357.34 |
| TTFB total, template turns only | 50 | 172.86 | 174.56 | 171.59 | 174.79 | 172.94 |

Turns: 250 across 50 calls (200 LLM-call turns, 50 zero-LLM template turns; opening turn excluded — no VAD timestamp).

## `local` mode

LOCAL mode: no sleeps at all. Numbers below measure this codebase's own cost with simulate providers (pure Python + SQLite + numpy frame synthesis). They are NOT what a production deployment with real providers will see.

| Metric (ms) | n | p50 | p95 | min | max | mean |
|---|---|---|---|---|---|---|
| ASR hop (vad_end -> asr_final) | 250 | 0.00 | 0.00 | 0.00 | 0.05 | 0.00 |
| LLM TTFT hop (asr_final -> llm_first_token), LLM turns | 200 | 0.84 | 1.11 | 0.75 | 1.83 | 0.88 |
| TTS TTFB hop (llm/asr -> tts_first_audio_sent) | 250 | 1.11 | 2.22 | 0.01 | 3.16 | 1.14 |
| **TTFB total** (vad_end -> tts_first_audio_sent), all turns | 250 | 1.46 | 3.17 | 0.80 | 4.05 | 1.86 |
| TTFB total, LLM turns only | 200 | 2.21 | 3.31 | 0.80 | 4.05 | 2.03 |
| TTFB total, template turns only | 50 | 1.11 | 1.57 | 1.02 | 1.75 | 1.18 |

Turns: 250 across 50 calls (200 LLM-call turns, 50 zero-LLM template turns; opening turn excluded — no VAD timestamp).

## Reading this against the ~350 ms TTFB bar

- Configured inputs sum to 350 ms (90 ASR + 180 LLM TTFT + 80 TTS) for an LLM turn. Measured configured p50 TTFB on LLM turns: **356.63 ms** (p95 364.10 ms) — that is the configured budget plus this code's overhead, NOT a provider measurement.
- Zero-LLM template turns (e.g. a verification reprompt) skip the LLM hop entirely; configured p50 TTFB on those turns: **172.86 ms** (ASR + TTS configured hops + code overhead). Tool turns that speak a template confirmation still carry one LLM call for interpretation, so they count as LLM turns.
- Local mode (no sleeps) p50 TTFB: **1.462 ms**, p95 **3.165 ms** — this is only the cost of our own code with simulate providers.

## What is measured vs configured vs NOT TESTED

- **Configured (inputs):** asr 90 ms, llm_first_token 180 ms, tts_first_audio 80 ms.
- **Measured by our code:** every timestamp in the waterfall, per-hop deltas, p50/p95 above, SQLite row per call, per-call JSON files.
- **NOT TESTED:** real Deepgram/OpenAI/ElevenLabs/Cartesia latency, telephony network jitter, Arabic ASR accuracy, real-world VAD tuning.
