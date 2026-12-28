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
| ASR hop (vad_end -> asr_final) | 250 | 90.74 | 92.21 | 90.03 | 93.06 | 90.82 |
| LLM TTFT hop (asr_final -> llm_first_token), LLM turns | 200 | 182.60 | 188.86 | 180.95 | 192.29 | 183.94 |
| TTS TTFB hop (llm/asr -> tts_first_audio_sent) | 250 | 82.62 | 87.58 | 80.15 | 92.61 | 83.12 |
| **TTFB total** (vad_end -> tts_first_audio_sent), all turns | 250 | 356.36 | 364.51 | 171.56 | 371.97 | 321.09 |
| TTFB total, LLM turns only | 200 | 357.40 | 364.68 | 351.83 | 371.97 | 358.01 |
| TTFB total, template turns only | 50 | 173.19 | 175.63 | 171.56 | 175.83 | 173.42 |

Turns: 250 across 50 calls (200 LLM-call turns, 50 zero-LLM template turns; opening turn excluded — no VAD timestamp).

## `local` mode

LOCAL mode: no sleeps at all. Numbers below measure this codebase's own cost with simulate providers (pure Python + SQLite + numpy frame synthesis). They are NOT what a production deployment with real providers will see.

| Metric (ms) | n | p50 | p95 | min | max | mean |
|---|---|---|---|---|---|---|
| ASR hop (vad_end -> asr_final) | 250 | 0.00 | 0.00 | 0.00 | 0.01 | 0.00 |
| LLM TTFT hop (asr_final -> llm_first_token), LLM turns | 200 | 0.82 | 0.98 | 0.72 | 2.84 | 0.84 |
| TTS TTFB hop (llm/asr -> tts_first_audio_sent) | 250 | 1.05 | 1.94 | 0.01 | 2.65 | 1.07 |
| **TTFB total** (vad_end -> tts_first_audio_sent), all turns | 250 | 1.38 | 2.84 | 0.77 | 5.49 | 1.75 |
| TTFB total, LLM turns only | 200 | 2.09 | 2.88 | 0.77 | 5.49 | 1.91 |
| TTFB total, template turns only | 50 | 1.05 | 1.27 | 1.01 | 1.34 | 1.08 |

Turns: 250 across 50 calls (200 LLM-call turns, 50 zero-LLM template turns; opening turn excluded — no VAD timestamp).

## Reading this against the ~350 ms TTFB bar

- Configured inputs sum to 350 ms (90 ASR + 180 LLM TTFT + 80 TTS) for an LLM turn. Measured configured p50 TTFB on LLM turns: **357.40 ms** (p95 364.68 ms) — that is the configured budget plus this code's overhead, NOT a provider measurement.
- Zero-LLM template turns (e.g. a verification reprompt) skip the LLM hop entirely; configured p50 TTFB on those turns: **173.19 ms** (ASR + TTS configured hops + code overhead). Tool turns that speak a template confirmation still carry one LLM call for interpretation, so they count as LLM turns.
- Local mode (no sleeps) p50 TTFB: **1.382 ms**, p95 **2.843 ms** — this is only the cost of our own code with simulate providers.

## What is measured vs configured vs NOT TESTED

- **Configured (inputs):** asr 90 ms, llm_first_token 180 ms, tts_first_audio 80 ms.
- **Measured by our code:** every timestamp in the waterfall, per-hop deltas, p50/p95 above, SQLite row per call, per-call JSON files.
- **NOT TESTED:** real Deepgram/OpenAI/ElevenLabs/Cartesia latency, telephony network jitter, Arabic ASR accuracy, real-world VAD tuning.
