# Demo script — 6–7 minutes

Everything below runs offline; no keys, synthetic data only. Run commands from the repo root (`~/repos/voice-collections-agent`).

## 1. The result first (30 s)

```bash
python -m voiceagent eval
```

Expected: `Eval scorecard: 25/25 scenarios passed`. Point at the categories in `reports/eval-scorecard.md`: verification fail ×2, balance pre-verification with an adversarial LLM leak blocked by the guard (S08), PTP policy boundary / out-of-policy / supervisor exception, dispute → handoff (S11), hostile (S12), Arabic-only (S13), EN→AR and AR→EN code-switch (S14/S15), repeated question (S16), noisy line (S17), barge-in during speech / LLM (S18/S19), tool failure (S20/S21), idempotent PTP retry (S22), human pre-verification (S23), partial facts across turns (S24).

Line: "The assertions run against the live call result and the SQLite rows — promises, tool calls — not against a canned transcript."

## 2. One call end to end (90 s)

```bash
python -m voiceagent call --scenario S01_happy_path
```

Walk the transcript aloud:
1. greeting template (no account data yet);
2. caller gives 4821 / 1984 → verified → **only now** the prompt can contain "balance=1,240.00 AED, due 2026-12-01";
3. "How much do I owe?" → balance + offer;
4. "Please send me the payment link" → `send_payment_link` tool call → link_confirmation template;
5. "I promise to pay 300 dirhams on January 5th" → `log_promise_to_pay` tool ok → closing template.

Then the waterfall (`turn 0..3 | ASR ~90.5 | LLM ~183 | TTS ~82 | TTFB ~354–368 ms`): "TTFB is end-of-speech to first audio byte, measured with one clock; the 90/180/80 are configured inputs, not provider measurements."

## 3. Barge-in and the Arabic/guard paths (90 s)

```bash
python -m voiceagent call --scenario S18_barge_in_during_disclosure
python -m voiceagent call --scenario S08_balance_before_verification_guard
python -m voiceagent call --scenario S13_arabic_only_happy
```

- S18: speaking balance is interrupted after frame 8 — TTS stops within a frame, the interrupting question is its own turn, call still reaches an agreement. (Same behaviour verified by `pytest -q tests/test_bargein.py`.)
- S08: caller asks for the balance before verifying; the simulated LLM is rigged to leak `1,240.00` — the output guard replaces it with a refusal and logs `guard_blocked_disclosure`.
- S13: Arabic-only call, every reply in Arabic.

## 4. Latency split (60 s)

```bash
python -m voiceagent bench --n 50
```

Open `reports/latency.md` and point at the two separate sections:
- `configured`: p50 TTFB 356.36 ms all turns; LLM turns 357.40 ms; zero-LLM template turns 173.19 ms. "This is the configured budget (90+180+80 = 350 ms) plus ~7 ms of our code; it is not a Deepgram/OpenAI/ElevenLabs measurement."
- `local`: p50 1.38 ms, p95 2.84 ms — "only our code, no sleeps, simulate providers."
- Per-call JSON exists at `reports/latency/configured/call-00.json` … `call-49.json`.

## 5. Cost lever (60 s)

```bash
python -m voiceagent cost
```

Open `reports/cost.md`: before 7,260 tokens/call and 4.04 LLM calls; after 3,961 tokens and 2.88 calls — **3,299 tokens avoided per call (45.4% of LLM tokens)**. Per-kind table: greeting 29,986; verification_prompt 3,758; link_confirmation 25,725; closing 69,702 over 25 calls. Say the caveat: prices are illustrative, token counts approximate, TTS dominates total cost so the total-cost saving is 2.5% — the lever is an LLM lever.

## 6. If they ask to see it stream (optional, 60 s)

```bash
python scripts/smoke_ws.py
python scripts/smoke_ws.py --barge-in
# or run the server and connect a WS client to ws://127.0.0.1:8765/ws/call
python -m voiceagent serve --port 8765
```

Smoke test sends 320-byte 8 kHz PCM16 frames, gets back agent audio frames + JSON events, ends with `outcome=agreement_logged`; `--barge-in` runs the server with realtime frame pacing and has the caller talk over the greeting — `call_end` reports `barge_ins` and `interrupted_speaks ≥ 1`, and the call still ends in an agreement. Mention the protocol: `/ws/call`, binary 20 ms frames both ways; VAD speech onset during agent speech triggers barge-in.

## Questions to expect (honest answers)

- **"Is 350 ms measured?"** No — 350 ms is the configured hop sum (90+180+80); the measured configured p50 is 357.40 ms including ~7 ms of our code. Real providers are NOT TESTED; the real adapters exist and read env keys.
- **"Does Arabic work with real ASR?"** NOT TESTED. Scripted Arabic text flows through the same state machine; `simulate` NLU is keyword-based; real Arabic ASR accuracy would need measurement.
- **"What's the first thing you'd revisit?"** Real-provider latency and Arabic ASR accuracy; the configured p50 already sits just above the bar by construction.
- **"Why not multi-agent?"** Every extra LLM hop is in the TTFB budget; hard rules belong in code; see ADR-001.
- **"What about UAE debt-collection rules?"** Flagged for qualified legal review, not asserted. Synthetic data, consent line in the greeting, transcripts are PII in production — see README compliance section.
