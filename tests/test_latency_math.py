"""Latency math tests: waterfall identity, template turns, percentiles, engine timestamps."""
import asyncio

import pytest

from conftest import make_agent  # noqa: F401  (path setup)
from voiceagent.engine import EngineConfig, run_scenario
from voiceagent.latency import (
    compute_call_latencies, compute_turn_latency, percentile, summarize,
)
from voiceagent.models import CallResult, TurnWaterfall
from voiceagent.scenarios import load_scenarios


def test_ttfb_is_sum_of_hops():
    wf = TurnWaterfall(turn_index=0, vad_end_of_speech=10.0, asr_final=10.090,
                       llm_first_token=10.270, tts_first_audio_sent=10.350)
    tl = compute_turn_latency(wf)
    assert tl.asr_ms == pytest.approx(90.0)
    assert tl.llm_ms == pytest.approx(180.0)
    assert tl.tts_ms == pytest.approx(80.0)
    assert tl.ttfb_ms == pytest.approx(350.0)
    assert tl.ttfb_ms == pytest.approx(tl.asr_ms + tl.llm_ms + tl.tts_ms)


def test_template_turn_has_no_llm_hop():
    wf = TurnWaterfall(turn_index=1, vad_end_of_speech=20.0, asr_final=20.090,
                       llm_first_token=20.090, tts_first_audio_sent=20.170, template=True)
    tl = compute_turn_latency(wf)
    assert tl.llm_ms == 0.0
    assert tl.ttfb_ms == pytest.approx(170.0)
    assert tl.template is True


def test_incomplete_waterfall_returns_none():
    assert compute_turn_latency(TurnWaterfall(turn_index=0)) is None


def test_percentile_linear_interpolation():
    vals = [10, 20, 30, 40, 50]
    assert percentile(vals, 50) == pytest.approx(30.0)
    assert percentile(vals, 95) == pytest.approx(48.0)
    assert percentile([7.0], 95) == pytest.approx(7.0)
    assert percentile([], 50) == 0.0


def test_summarize():
    s = summarize([1.0, 2.0, 3.0, 4.0, 5.0])
    assert s["n"] == 5 and s["p50"] == pytest.approx(3.0)
    assert s["min"] == 1.0 and s["max"] == 5.0 and s["mean"] == pytest.approx(3.0)
    assert summarize([])["n"] == 0


@pytest.fixture
def storage(tmp_path):
    from voiceagent.storage import Storage
    s = Storage(tmp_path / "calls.db")
    yield s
    s.close()


def _sc(sid):
    _, scenarios = load_scenarios()
    return next(s for s in scenarios if s.id == sid)


def _s01():
    return _sc("S01_happy_path")


def test_engine_local_waterfall_identities(storage):
    res = asyncio.run(run_scenario(
        _s01(), storage=storage, config=EngineConfig(mode="local", call_id="lat-local")))
    tls = compute_call_latencies(res)
    assert len(tls) == 4  # 4 caller turns -> 4 agent replies with waterfalls
    for tl in tls:
        assert tl.asr_ms >= 0 and tl.llm_ms >= 0 and tl.tts_ms >= 0
        assert tl.ttfb_ms == pytest.approx(tl.asr_ms + tl.llm_ms + tl.tts_ms, rel=1e-9)
    llm_turns = [t for t in tls if not t.template]
    tpl_turns = [t for t in tls if t.template]
    # S01: every caller turn needs one LLM call (verify disclosure, balance, link intent, PTP intent)
    assert len(llm_turns) == 4 and len(tpl_turns) == 0
    assert all(t.llm_ms > 0.0 for t in llm_turns)
    # every call wrote its waterfall rows to SQLite
    assert storage.count_rows("waterfalls", "lat-local") == 4

    # S07 has a wrong-attempt verification reprompt: zero LLM calls that turn
    res7 = asyncio.run(run_scenario(
        _sc("S07_verification_retry_then_decline"), storage=storage,
        config=EngineConfig(mode="local", call_id="lat-local-7")))
    tls7 = compute_call_latencies(res7)
    assert len(tls7) == 3
    assert tls7[0].template is True and tls7[0].llm_ms == 0.0      # verification_prompt template
    assert tls7[0].ttfb_ms == pytest.approx(tls7[0].asr_ms + tls7[0].tts_ms, rel=1e-9)
    assert tls7[1].template is False and tls7[1].llm_ms > 0.0
    assert tls7[2].template is False and tls7[2].llm_ms > 0.0


def test_engine_configured_waterfall_matches_configured_inputs(storage):
    res = asyncio.run(run_scenario(
        _s01(), storage=storage, config=EngineConfig(mode="configured", call_id="lat-cfg")))
    tls = compute_call_latencies(res)
    for tl in tls:
        assert tl.asr_ms >= 90.0 - 1.0
        if tl.template:
            assert tl.llm_ms == 0.0
            assert tl.ttfb_ms >= 170.0 - 1.0           # ASR 90 + TTS 80
        else:
            assert tl.llm_ms >= 180.0 - 1.0
            assert tl.ttfb_ms >= 350.0 - 1.0           # 90 + 180 + 80 configured budget
            assert tl.ttfb_ms < 600.0
    assert compute_turn_latency(res.waterfalls[0]) is not None
