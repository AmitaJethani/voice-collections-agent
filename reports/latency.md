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
| ASR hop (vad_end -> asr_final) | 250 | 107.91 | 596.51 | 90.24 | 1005.80 | 176.24 |
| LLM TTFT hop (asr_final -> llm_first_token), LLM turns | 200 | 221.52 | 334.94 | 185.07 | 373.59 | 237.19 |
| TTS TTFB hop (llm/asr -> tts_first_audio_sent) | 250 | 171.91 | 452.91 | 80.71 | 930.75 | 208.67 |
| **TTFB total** (vad_end -> tts_first_audio_sent), all turns | 250 | 528.29 | 1002.45 | 190.57 | 1369.17 | 574.66 |
| TTFB total, LLM turns only | 200 | 525.43 | 853.08 | 369.56 | 1369.17 | 560.41 |
| TTFB total, template turns only | 50 | 630.27 | 1158.30 | 190.57 | 1278.49 | 631.65 |

Turns: 250 across 50 calls (200 LLM-call turns, 50 zero-LLM template turns; opening turn excluded — no VAD timestamp).

## `local` mode

LOCAL mode: no sleeps at all. Numbers below measure this codebase's own cost with simulate providers (pure Python + SQLite + numpy frame synthesis). They are NOT what a production deployment with real providers will see.

| Metric (ms) | n | p50 | p95 | min | max | mean |
|---|---|---|---|---|---|---|
| ASR hop (vad_end -> asr_final) | 250 | 0.02 | 0.04 | 0.01 | 0.17 | 0.02 |
| LLM TTFT hop (asr_final -> llm_first_token), LLM turns | 200 | 5.64 | 10.63 | 3.42 | 15.71 | 6.37 |
| TTS TTFB hop (llm/asr -> tts_first_audio_sent) | 250 | 12.28 | 26.78 | 0.02 | 45.85 | 12.60 |
| **TTFB total** (vad_end -> tts_first_audio_sent), all turns | 250 | 16.64 | 34.64 | 3.46 | 45.88 | 17.72 |
| TTFB total, LLM turns only | 200 | 16.67 | 35.79 | 3.46 | 45.21 | 17.95 |
| TTFB total, template turns only | 50 | 15.31 | 28.46 | 9.70 | 45.88 | 16.81 |

Turns: 250 across 50 calls (200 LLM-call turns, 50 zero-LLM template turns; opening turn excluded — no VAD timestamp).

## Reading this against the ~350 ms TTFB bar

- Configured inputs sum to 350 ms (90 ASR + 180 LLM TTFT + 80 TTS) for an LLM turn. Measured configured p50 TTFB on LLM turns: **525.43 ms** (p95 853.08 ms) — that is the configured budget plus this code's overhead, NOT a provider measurement.
- Zero-LLM template turns (e.g. a verification reprompt) skip the LLM hop entirely; configured p50 TTFB on those turns: **630.27 ms** (ASR + TTS configured hops + code overhead). Tool turns that speak a template confirmation still carry one LLM call for interpretation, so they count as LLM turns.
- Local mode (no sleeps) p50 TTFB: **16.644 ms**, p95 **34.637 ms** — this is only the cost of our own code with simulate providers.

## What is measured vs configured vs NOT TESTED

- **Configured (inputs):** asr 90 ms, llm_first_token 180 ms, tts_first_audio 80 ms.
- **Measured by our code:** every timestamp in the waterfall, per-hop deltas, p50/p95 above, SQLite row per call, per-call JSON files.
- **NOT TESTED:** real Deepgram/OpenAI/ElevenLabs/Cartesia latency, telephony network jitter, Arabic ASR accuracy, real-world VAD tuning.
