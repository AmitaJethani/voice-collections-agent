# ADR-002: Streaming audio pipeline with barge-in cancellation

- Status: Accepted
- Date: 2026-12-28
- Context: WebSocket transport, 8 kHz mono PCM16, 20 ms frames; callers interrupt.

## Context

The brief requires: a streaming WS endpoint carrying 20 ms frames in and out, VAD with end-of-utterance after N ms silence, and **barge-in**: caller speech while the agent speaks cancels TTS within one frame, aborts in-flight LLM work, drops stale responses and listens again. The subtle risk is side effects: a promise-to-pay or payment link must not be half-executed because a slow LLM reply was interrupted.

## Decision

1. **Transport**: `websockets` server at `/ws/call`; binary frames are 320-byte PCM16 (8 kHz mono, 20 ms). Optional JSON text events (`caller_text`, `agent_text`, `call_end`) are demo/debug metadata.
2. **Endpointing**: `EnergyVad` (`vad.py`) — RMS threshold, 2 voiced frames to open speech, 500 ms trailing silence → `speech_end` → ASR finalize. Speech onset while the agent is busy emits a barge-in.
3. **Generation counter** (`pipeline.py:CallPipeline`): every accepted speech onset while speaking/thinking bumps `_gen` and sets a cancel timestamp. `speak()` checks `_gen` before every frame send, so at most the in-flight frame is delivered after cancellation (`frames_after_cancel ≤ 1`, measured 0 in tests). `run_cancellable()` wraps the LLM phase: on barge-in it cancels the task, catches `CancelledError` when `_gen` changed, and if a stubborn task still returns later the generation check drops the result as stale (`stale_drops`).
4. **Prepare / apply split** (`agent.py`): `prepare_turn()` is pure and cancellable (reads state, parses facts, awaits the brain); `apply_decision()` performs state transitions and tool calls synchronously after the decision is accepted; `finalize()` runs the optional template-compose call. A barge-in during LLM generation therefore cancels before any tool side effect; a barge-in during TTS happens after the decision was accepted, so the committed side effect (link sent / promise logged) stands and only the rest of the audio is dropped — the honest behaviour for a real call.
5. **Tool turns + templates**: tool confirmation lines are templates when the lever is ON; with the lever OFF they become a compose LLM call in `finalize()`.

## Consequences

- **Positive**: deterministic barge-in semantics that are unit-testable without wall-clock races (the interrupt is triggered deterministically after the Nth frame or after T ms of a slow LLM call). Measured: S18/S19 pass; unit test shows 0 frames after cancel, LLM abort in ~30 ms instead of waiting 500 ms, stale drop when cancellation is swallowed.
- **Negative**: a cancelled LLM turn may have already consumed provider tokens (unavoidable); a barge-in mid-confirmation cannot un-send a link or un-log a promise; VAD is energy-only (tuning on telephony audio NOT TESTED).
- **Reversibility**: medium. The generation-counter pattern is transport-agnostic; replacing the WebSocket/server with a telephony media stream (e.g. SIP/WebRTC bridge) keeps `CallPipeline` unchanged. Moving VAD to an external/cloud endpoint service would change `vad.py` only.

## Alternatives rejected

1. **Half-duplex: let the agent finish speaking before listening** — violates barge-in requirement; callers hear stale text after interrupting; feels broken.
2. **Cancel at sentence/TTS-chunk boundary (e.g. after 200 ms of audio)** — adds up to several frames of stale speech after interruption; worse than frame-level check with ≤1 frame bound.
3. **Don't abort the LLM, just mute the output** — wastes tokens and creates stale-response races (two replies for one state); the generation check alone is already the second line of defence for tasks that ignore cancellation.
4. **External VAD/ASR streaming sockets (Deepgram WS)** — better accuracy likely, but adds provider dependency; adapters exist as NOT TESTED skeletons, the local pipeline is what is tested.
