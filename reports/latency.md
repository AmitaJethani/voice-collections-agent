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
| ASR hop (vad_end -> asr_final) | 250 | 90.77 | 94.19 | 90.05 | 119.36 | 91.42 |
| LLM TTFT hop (asr_final -> llm_first_token), LLM turns | 200 | 182.15 | 184.75 | 181.21 | 202.33 | 182.49 |
| TTS TTFB hop (llm/asr -> tts_first_audio_sent) | 250 | 82.97 | 101.06 | 80.15 | 136.21 | 85.30 |
| **TTFB total** (vad_end -> tts_first_audio_sent), all turns | 250 | 355.30 | 375.32 | 172.64 | 408.81 | 322.71 |
| TTFB total, LLM turns only | 200 | 356.05 | 377.33 | 352.15 | 408.81 | 359.24 |
| TTFB total, template turns only | 50 | 174.50 | 185.79 | 172.64 | 202.21 | 176.62 |

Turns: 250 across 50 calls (200 LLM-call turns, 50 zero-LLM template turns; opening turn excluded — no VAD timestamp).

## `local` mode

LOCAL mode: no sleeps at all. Numbers below measure this codebase's own cost with simulate providers (pure Python + SQLite + numpy frame synthesis). They are NOT what a production deployment with real providers will see.

| Metric (ms) | n | p50 | p95 | min | max | mean |
|---|---|---|---|---|---|---|
| ASR hop (vad_end -> asr_final) | 250 | 0.00 | 0.01 | 0.00 | 0.06 | 0.01 |
| LLM TTFT hop (asr_final -> llm_first_token), LLM turns | 200 | 0.91 | 1.23 | 0.75 | 2.07 | 0.94 |
| TTS TTFB hop (llm/asr -> tts_first_audio_sent) | 250 | 1.82 | 2.70 | 0.01 | 4.39 | 1.55 |
| **TTFB total** (vad_end -> tts_first_audio_sent), all turns | 250 | 2.28 | 3.70 | 0.79 | 5.45 | 2.31 |
| TTFB total, LLM turns only | 200 | 2.57 | 3.98 | 0.79 | 5.45 | 2.40 |
| TTFB total, template turns only | 50 | 1.95 | 2.61 | 1.57 | 2.91 | 1.95 |

Turns: 250 across 50 calls (200 LLM-call turns, 50 zero-LLM template turns; opening turn excluded — no VAD timestamp).

## Reading this against the ~350 ms TTFB bar

- Configured inputs sum to 350 ms (90 ASR + 180 LLM TTFT + 80 TTS) for an LLM turn. Measured configured p50 TTFB on LLM turns: **356.05 ms** (p95 377.33 ms) — that is the configured budget plus this code's overhead, NOT a provider measurement.
- Zero-LLM template turns (e.g. a verification reprompt) skip the LLM hop entirely; configured p50 TTFB on those turns: **174.50 ms** (ASR + TTS configured hops + code overhead). Tool turns that speak a template confirmation still carry one LLM call for interpretation, so they count as LLM turns.
- Local mode (no sleeps) p50 TTFB: **2.283 ms**, p95 **3.702 ms** — this is only the cost of our own code with simulate providers.

## What is measured vs configured vs NOT TESTED

- **Configured (inputs):** asr 90 ms, llm_first_token 180 ms, tts_first_audio 80 ms.
- **Measured by our code:** every timestamp in the waterfall, per-hop deltas, p50/p95 above, SQLite row per call, per-call JSON files.
- **NOT TESTED:** real Deepgram/OpenAI/ElevenLabs/Cartesia latency, telephony network jitter, Arabic ASR accuracy, real-world VAD tuning.
