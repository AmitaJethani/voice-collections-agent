"""Streaming call pipeline with barge-in cancellation.

Contract under test:
  * Caller speech while the agent is speaking -> TTS is cancelled within one
    frame; any frames already in flight are bounded by `frames_after_cancel`.
  * Caller speech while the LLM is generating -> the in-flight LLM task is
    aborted and its result is dropped (never spoken).
  * A response that finished after a newer caller utterance arrived (generation
    mismatch) is discarded as stale.
  * Tool side effects run ONLY after the decision is accepted (prepare vs
    apply split in agent.py), so a barge-in during LLM generation cannot
    half-execute a tool.

Used by the WebSocket server, the barge-in eval scenarios and the tests.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .providers import frames_for_text


@dataclass
class SpeakResult:
    text: str
    total_frames: int
    frames_sent: int
    frames_after_cancel: int
    interrupted: bool
    started_at: float
    first_audio_ts: Optional[float]
    ended_at: float


class CallPipeline:
    def __init__(
        self,
        agent,
        tts,
        *,
        clock: Callable[[], float] = time.time,
        frame_delay: float = 0.0,
        send_audio: Optional[Callable[[bytes], Any]] = None,
    ):
        self.agent = agent
        self.tts = tts
        self.clock = clock
        self.frame_delay = frame_delay
        self.send_audio = send_audio
        self._gen = 0
        self._speaking = False
        self._llm_inflight = False
        self._llm_task: Optional[asyncio.Task] = None
        self._cancel_ts: Optional[float] = None
        self.metrics: dict[str, Any] = {
            "barge_ins": 0,
            "barge_ins_during_speech": 0,
            "barge_ins_during_llm": 0,
            "llm_aborts": 0,
            "stale_drops": 0,
            "interrupted_speaks": 0,
            "max_frames_after_cancel": 0,
        }

    @property
    def generation(self) -> int:
        return self._gen

    # -- VAD callback -------------------------------------------------------
    def caller_speech_started(self) -> bool:
        """Called synchronously by VAD on speech onset (barge-in candidate)."""
        busy = self._speaking or self._llm_inflight
        if not busy:
            return False
        self._gen += 1
        self._cancel_ts = self.clock()
        self.metrics["barge_ins"] += 1
        if self._speaking:
            self.metrics["barge_ins_during_speech"] += 1
        if self._llm_inflight and self._llm_task is not None and not self._llm_task.done():
            self.metrics["barge_ins_during_llm"] += 1
            self._llm_task.cancel()
            self.metrics["llm_aborts"] += 1
        return True

    # -- speak ---------------------------------------------------------------
    async def speak(self, text: str, lang: str = "en",
                    interrupt_after_frames: Optional[int] = None) -> SpeakResult:
        gen = self._gen
        self._speaking = True
        self._cancel_ts = None
        frames_sent = 0
        frames_after_cancel = 0
        first_ts: Optional[float] = None
        started = self.clock()
        total = frames_for_text(text)
        interrupted = False
        try:
            async for frame in self.tts.stream(text, lang):
                if self._gen != gen:
                    interrupted = True
                    break
                if self.send_audio is not None:
                    res = self.send_audio(frame)
                    if asyncio.iscoroutine(res):
                        await res
                frames_sent += 1
                now = self.clock()
                if first_ts is None:
                    first_ts = now
                if self._cancel_ts is not None and now >= self._cancel_ts:
                    frames_after_cancel += 1
                if interrupt_after_frames is not None and frames_sent == interrupt_after_frames:
                    self.caller_speech_started()
                if self.frame_delay:
                    await asyncio.sleep(self.frame_delay)
                else:
                    await asyncio.sleep(0)
            if self._gen != gen:
                interrupted = True
        finally:
            self._speaking = False
        ended = self.clock()
        if interrupted:
            self.metrics["interrupted_speaks"] += 1
            self.metrics["max_frames_after_cancel"] = max(
                self.metrics["max_frames_after_cancel"], frames_after_cancel
            )
        return SpeakResult(
            text=text,
            total_frames=total,
            frames_sent=frames_sent,
            frames_after_cancel=frames_after_cancel,
            interrupted=interrupted,
            started_at=started,
            first_audio_ts=first_ts,
            ended_at=ended,
        )

    # -- LLM turn with cancellation -----------------------------------------
    async def run_cancellable(self, coro_factory: Callable[[], Any],
                              interrupt_after_ms: Optional[int] = None) -> Any:
        """Await an LLM-phase coroutine; barge-in cancels it and returns None."""
        gen = self._gen
        self._llm_inflight = True
        task = asyncio.create_task(coro_factory())
        self._llm_task = task
        trigger: Optional[asyncio.Task] = None
        if interrupt_after_ms is not None:
            async def _trigger():
                await asyncio.sleep(interrupt_after_ms / 1000.0)
                self.caller_speech_started()
            trigger = asyncio.create_task(_trigger())
        try:
            result = await task
        except asyncio.CancelledError:
            if gen != self._gen:
                return None  # cancelled by our own barge-in
            raise
        finally:
            self._llm_inflight = False
            if trigger is not None and not trigger.done():
                trigger.cancel()
        if gen != self._gen:
            self.metrics["stale_drops"] += 1
            return None
        return result
