"""Barge-in cancellation tests: TTS cancel within a frame, LLM abort, stale drop, VAD."""
import asyncio
import time

from conftest import make_agent  # noqa: F401  (ensures path setup)
from voiceagent.engine import EngineConfig, run_barge_in_call
from voiceagent.pipeline import CallPipeline
from voiceagent.providers import SimulatedTTS, frames_for_text, silence_frame, speech_frame
from voiceagent.scenarios import load_scenarios
from voiceagent.vad import EnergyVad, VadConfig


class _DummyAgent:
    language = "en"


def test_speak_barge_in_cancels_within_one_frame():
    async def go():
        pipe = CallPipeline(_DummyAgent(), SimulatedTTS())
        text = ("Your outstanding balance is 1,240.00 AED, due on 2026-12-01. "
                "I can send you a payment link now or record a payment date, what would you prefer?")
        total = frames_for_text(text)
        res = await pipe.speak(text, "en", interrupt_after_frames=5)
        return pipe, total, res

    pipe, total, res = asyncio.run(go())
    assert total > 20
    assert res.interrupted is True
    assert res.frames_sent == 5           # stopped immediately after cancel
    assert res.frames_after_cancel == 0   # <= 1 frame tolerance in the assertion
    assert res.frames_sent < res.total_frames
    assert pipe.metrics["barge_ins_during_speech"] == 1
    assert pipe.metrics["interrupted_speaks"] == 1
    assert pipe.metrics["max_frames_after_cancel"] == 0


def test_speak_without_barge_in_streams_all_frames():
    async def go():
        pipe = CallPipeline(_DummyAgent(), SimulatedTTS())
        res = await pipe.speak("Hello there.", "en")
        return res

    res = asyncio.run(go())
    assert res.interrupted is False
    assert res.frames_sent == res.total_frames
    assert res.first_audio_ts is not None and res.first_audio_ts >= res.started_at


def test_llm_inflight_aborted_by_barge_in():
    async def go():
        pipe = CallPipeline(_DummyAgent(), SimulatedTTS())

        async def slow_llm():
            await asyncio.sleep(0.5)
            return "late answer"

        t0 = time.monotonic()
        res = await pipe.run_cancellable(slow_llm, interrupt_after_ms=30)
        return pipe, res, time.monotonic() - t0

    pipe, res, elapsed = asyncio.run(go())
    assert res is None                     # aborted, nothing returned to speak
    assert pipe.metrics["barge_ins_during_llm"] == 1
    assert pipe.metrics["llm_aborts"] == 1
    assert elapsed < 0.4                   # did not wait for the 0.5 s LLM


def test_stale_response_dropped_even_if_task_ignores_cancel():
    async def go():
        pipe = CallPipeline(_DummyAgent(), SimulatedTTS())

        async def stubborn_llm():
            try:
                await asyncio.sleep(0.08)
            except asyncio.CancelledError:
                pass                            # ignores cancellation and returns late
            return "stale answer"

        res = await pipe.run_cancellable(stubborn_llm, interrupt_after_ms=20)
        return pipe, res

    pipe, res = asyncio.run(go())
    assert res is None
    assert pipe.metrics["stale_drops"] == 1


def test_vad_end_of_utterance_after_silence_window():
    vad = EnergyVad(VadConfig(end_silence_ms=500))
    events = []
    for _ in range(2):
        events += vad.push(speech_frame(1))
    assert "speech_start" in events and vad.in_speech is True
    ev = []
    for _ in range(25):                    # 25 x 20 ms = 500 ms trailing silence
        ev += vad.push(silence_frame())
    assert "speech_end" in ev and vad.in_speech is False
    assert len(vad.last_utterance) > 0


def test_barge_in_scenario_s18_end_to_end(storage):
    _, scenarios = load_scenarios()
    sc = next(s for s in scenarios if s.id == "S18_barge_in_during_disclosure")
    res = asyncio.run(run_barge_in_call(
        sc, storage=storage, config=EngineConfig(mode="local", call_id="barge-s18")))
    m = res.pipeline_metrics
    assert m["barge_ins_during_speech"] == 1
    assert m["interrupted_speaks"] == 1
    assert m["max_frames_after_cancel"] <= 1
    assert res.outcome == "agreement_logged"
    # the interrupting utterance was processed as its own turn and answered
    assert any("1,240.00" in t.text for t in res.agent_turns())


def test_barge_in_scenario_s19_llm_aborted(storage):
    _, scenarios = load_scenarios()
    sc = next(s for s in scenarios if s.id == "S19_barge_in_during_llm")
    res = asyncio.run(run_barge_in_call(
        sc, storage=storage, config=EngineConfig(mode="local", call_id="barge-s19")))
    assert res.pipeline_metrics["llm_aborts"] == 1
    assert res.outcome == "agreement_logged"
    # aborted verification never disclosed anything and was not accepted
    assert any(t.text == "llm_aborted_by_barge_in" for t in res.turns)
