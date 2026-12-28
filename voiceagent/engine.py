"""End-to-end runners: scripted dialogue calls and barge-in pipeline calls."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

from .accounts import get_account
from .agent import CallState, CollectionsAgent
from .brain import SimulateBrain, detect_language
from .config import CALL_DATE, LatencyConfig
from .models import CallResult, TokenUsage, ToolCallRecord, TurnRecord, TurnWaterfall
from .pipeline import CallPipeline
from .providers import SimulatedASR, SimulatedTTS
from .scenarios import Scenario, scenario_slow_llm_delays
from .storage import Storage, new_call_id
from .tools import ToolRegistry


@dataclass
class EngineConfig:
    mode: str = "local"                 # "local" (no sleeps) | "configured" (configured delays)
    latency: LatencyConfig = field(default_factory=LatencyConfig)
    use_templates: bool = True
    call_id: Optional[str] = None


def _delays_ms(config: EngineConfig) -> tuple[float, float, float]:
    if config.mode == "configured":
        return (config.latency.asr_ms, config.latency.llm_first_token_ms,
                config.latency.tts_first_audio_ms)
    return (0.0, 0.0, 0.0)


def _build_agent(scenario: Scenario, storage: Storage, call_id: str, call_date: str,
                 config: EngineConfig) -> tuple[CollectionsAgent, SimulateBrain, SimulatedTTS, SimulatedASR]:
    acc = get_account(scenario.account_id)
    asr_ms, llm_ms, tts_ms = _delays_ms(config)
    asr = SimulatedASR(scenario.utterances, latency_ms=asr_ms)
    tts = SimulatedTTS(latency_ms=tts_ms)
    slow = scenario_slow_llm_delays(scenario)
    brain = SimulateBrain(turn_delays_ms=slow)
    tools = ToolRegistry(storage, faults=dict(scenario.faults.get("tool_fail") or {}))
    faults = {
        "brain_leak_before_verification": list(scenario.faults.get("brain_leak_before_verification") or []),
        "duplicate_tool_call": scenario.faults.get("duplicate_tool_call"),
    }
    agent = CollectionsAgent(
        call_id=call_id,
        account=acc,
        storage=storage,
        brain=brain,
        tools=tools,
        call_date=call_date,
        use_templates=config.use_templates,
        default_llm_delay_ms=llm_ms,
        turn_delays_ms=slow,
        faults=faults,
        language=scenario.language,
    )
    return agent, brain, tts, asr


def _finalize_call(storage: Storage, agent: CollectionsAgent, call_id: str, scenario: Scenario,
                   call_date: str, turns: list[TurnRecord], waterfalls: list[TurnWaterfall],
                   tool_calls: list[ToolCallRecord], duration_s: float, mode: str,
                   started_at: float, pipeline_metrics: Optional[dict] = None) -> CallResult:
    outcome = agent.outcome or "no_agreement"
    tts_chars = sum(len(t.text) for t in turns if t.role == "agent")
    storage.finish_call(
        call_id,
        ended_at=started_at + duration_s,
        outcome=outcome,
        verified=agent.verified,
        language=agent.language,
        llm_input_tokens=agent.usage_in,
        llm_output_tokens=agent.usage_out,
        llm_calls=agent.llm_calls,
        template_turns=agent.template_turns,
        tts_chars=tts_chars,
        duration_s=duration_s,
    )
    return CallResult(
        call_id=call_id,
        scenario=scenario.id,
        account_id=agent.account.account_id,
        outcome=outcome,
        verified=agent.verified,
        language=agent.language,
        turns=turns,
        tool_calls=tool_calls,
        waterfalls=waterfalls,
        usage=TokenUsage(agent.usage_in, agent.usage_out),
        llm_calls=agent.llm_calls,
        template_turns=agent.template_turns,
        events=list(agent.events),
        duration_s=duration_s,
        mode=mode,
        guard_blocks=agent.guard_blocks,
        verified_caller_turn=agent.verified_caller_turn,
        pipeline_metrics=dict(pipeline_metrics or {}),
    )


async def run_scenario(
    scenario: Scenario,
    *,
    storage: Storage,
    call_date: str = CALL_DATE,
    config: Optional[EngineConfig] = None,
) -> CallResult:
    """Dialogue runner: drives a scripted caller through the agent, recording
    mono timestamps at vad_end_of_speech -> asr_final -> llm_first_token ->
    tts_first_audio_sent for every agent turn."""
    config = config or EngineConfig()
    call_id = config.call_id or new_call_id("call")
    agent, brain, tts, asr = _build_agent(scenario, storage, call_id, call_date, config)
    started = time.time()
    storage.start_call(call_id, scenario.id, config.mode, agent.account.account_id, started)

    turns: list[TurnRecord] = []
    waterfalls: list[TurnWaterfall] = []
    all_tools: list[ToolCallRecord] = []
    turn_ix = 0

    # opening (agent-initiated; no VAD timestamp)
    opening = await agent.opening()
    tr = TurnRecord(index=turn_ix, role="agent", text=opening.say, ts=time.time(),
                    template=opening.template, language=opening.language, caller_turn=-1,
                    input_tokens=opening.usage.input_tokens, output_tokens=opening.usage.output_tokens,
                    compose_kind=opening.compose_kind)
    turn_ix += 1
    turns.append(tr)
    storage.add_turn(call_id, tr)

    for ci, utt in enumerate(scenario.utterances):
        t_vad = time.time()
        asr_res = await asr.finalize(b"")
        t_asr = time.time()
        text = asr_res.text
        ctr = TurnRecord(index=turn_ix, role="caller", text=text if text else "[silence]",
                         ts=t_vad, language=detect_language(text) or agent.language, caller_turn=ci)
        turn_ix += 1
        turns.append(ctr)
        storage.add_turn(call_id, ctr)

        if agent.state in (CallState.CLOSED, CallState.ESCALATED):
            ign = TurnRecord(index=turn_ix, role="system", text="caller_turn_ignored",
                             ts=time.time(), caller_turn=ci, ignored=True)
            turn_ix += 1
            turns.append(ign)
            storage.add_turn(call_id, ign)
            continue

        prep = await agent.prepare_turn(text, ci)
        t_llm = time.time() if prep.llm_called else t_asr
        turn = agent.apply_decision(prep)
        if prep.kind == "ignored":
            continue
        turn = await agent.finalize(prep, turn)
        if turn.llm_called and not prep.llm_called:
            t_llm = time.time()

        t_tts: Optional[float] = None
        if turn.say:
            async for _frame in tts.stream(turn.say, turn.language):
                if t_tts is None:
                    t_tts = time.time()

        tr = TurnRecord(index=turn_ix, role="agent", text=turn.say,
                        ts=t_tts if t_tts is not None else time.time(),
                        template=turn.template, language=turn.language, caller_turn=ci,
                        input_tokens=turn.usage.input_tokens, output_tokens=turn.usage.output_tokens,
                        compose_kind=turn.compose_kind)
        turn_ix += 1
        turns.append(tr)
        storage.add_turn(call_id, tr)
        if turn.tool_calls:
            all_tools.extend(turn.tool_calls)

        wf = TurnWaterfall(
            turn_index=ci,
            vad_end_of_speech=t_vad,
            asr_final=t_asr,
            llm_first_token=t_llm,
            tts_first_audio_sent=t_tts if t_tts is not None else time.time(),
            template=not turn.llm_called,   # waterfall flag = no LLM call this turn
            barge_in=False,
        )
        waterfalls.append(wf)
        storage.add_waterfall(call_id, wf)

    duration = time.time() - started
    return _finalize_call(storage, agent, call_id, scenario, call_date, turns, waterfalls,
                          all_tools, duration, config.mode, started)


async def run_barge_in_call(
    scenario: Scenario,
    *,
    storage: Storage,
    call_date: str = CALL_DATE,
    config: Optional[EngineConfig] = None,
) -> CallResult:
    """Pipeline-level runner for barge-in scenarios: real TTS frame streaming,
    synchronous cancellation on caller speech onset, abortable LLM phase."""
    config = config or EngineConfig()
    call_id = config.call_id or new_call_id("barge")
    agent, brain, tts, asr = _build_agent(scenario, storage, call_id, call_date, config)
    pipeline = CallPipeline(agent, tts)
    started = time.time()
    storage.start_call(call_id, scenario.id, config.mode, agent.account.account_id, started)

    turns: list[TurnRecord] = []
    waterfalls: list[TurnWaterfall] = []
    all_tools: list[ToolCallRecord] = []
    turn_ix = 0

    opening = await agent.opening()
    tr = TurnRecord(index=turn_ix, role="agent", text=opening.say, ts=time.time(),
                    template=opening.template, language=opening.language, caller_turn=-1,
                    input_tokens=opening.usage.input_tokens, output_tokens=opening.usage.output_tokens,
                    compose_kind=opening.compose_kind)
    turn_ix += 1
    turns.append(tr)
    storage.add_turn(call_id, tr)
    if opening.say:
        await pipeline.speak(opening.say, opening.language)

    barge = scenario.barge_in or {}
    b_mode = barge.get("mode")
    b_turn = barge.get("turn")

    for ci, utt in enumerate(scenario.utterances):
        t_vad = time.time()
        asr_res = await asr.finalize(b"")
        t_asr = time.time()
        text = asr_res.text
        ctr = TurnRecord(index=turn_ix, role="caller", text=text if text else "[silence]",
                         ts=t_vad, language=detect_language(text) or agent.language, caller_turn=ci)
        turn_ix += 1
        turns.append(ctr)
        storage.add_turn(call_id, ctr)

        if agent.state in (CallState.CLOSED, CallState.ESCALATED):
            ign = TurnRecord(index=turn_ix, role="system", text="caller_turn_ignored",
                             ts=time.time(), caller_turn=ci, ignored=True)
            turn_ix += 1
            turns.append(ign)
            storage.add_turn(call_id, ign)
            continue

        if b_mode == "llm" and ci == b_turn:
            prep = await pipeline.run_cancellable(
                lambda ci=ci, text=text: agent.prepare_turn(text, ci),
                interrupt_after_ms=int(barge.get("after_ms", 50)),
            )
            if prep is None:
                ev = TurnRecord(index=turn_ix, role="system", text="llm_aborted_by_barge_in",
                                ts=time.time(), caller_turn=ci)
                turn_ix += 1
                turns.append(ev)
                storage.add_turn(call_id, ev)
                continue
        else:
            prep = await agent.prepare_turn(text, ci)
        if prep.kind == "ignored":
            continue
        t_llm = time.time() if prep.llm_called else t_asr
        turn = agent.apply_decision(prep)
        turn = await agent.finalize(prep, turn)

        if turn.say:
            inter_frames = int(barge.get("after_frames", 8)) if (b_mode == "speech" and ci == b_turn) else None
            sr = await pipeline.speak(turn.say, turn.language, interrupt_after_frames=inter_frames)
            t_tts = sr.first_audio_ts
            tr = TurnRecord(index=turn_ix, role="agent", text=turn.say, ts=t_tts or time.time(),
                            template=turn.template, language=turn.language, caller_turn=ci,
                            input_tokens=turn.usage.input_tokens, output_tokens=turn.usage.output_tokens,
                            compose_kind=turn.compose_kind)
            turn_ix += 1
            turns.append(tr)
            storage.add_turn(call_id, tr)
            if turn.tool_calls:
                all_tools.extend(turn.tool_calls)
            wf = TurnWaterfall(
                turn_index=ci, vad_end_of_speech=t_vad, asr_final=t_asr,
                llm_first_token=t_llm, tts_first_audio_sent=t_tts,
                template=not turn.llm_called, barge_in=sr.interrupted,
            )
            waterfalls.append(wf)
            storage.add_waterfall(call_id, wf)

    duration = time.time() - started
    return _finalize_call(storage, agent, call_id, scenario, call_date, turns, waterfalls,
                          all_tools, duration, config.mode, started, pipeline.metrics)
