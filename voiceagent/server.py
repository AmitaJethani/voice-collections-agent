"""WebSocket server: /ws/call — 8 kHz mono PCM16, 20 ms frames in and out.

Client -> server: binary PCM16 frames (20 ms = 320 bytes).
Server -> client: binary PCM16 frames (20 ms) with agent speech, plus JSON
text events for demo/debug: {"type": "caller_text"|"agent_text"|"call_end", ...}.

VAD runs on inbound frames. Speech onset while the agent is speaking (or
while the LLM is generating) triggers barge-in: TTS stops within a frame and
the in-flight LLM task is aborted. With the default `simulate` ASR provider,
the scenario's scripted caller utterances are replayed one per detected
utterance; with ASR_PROVIDER=deepgram each utterance buffer is sent to
Deepgram (NOT TESTED).
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Optional

from .accounts import get_account
from .agent import CallState, CollectionsAgent
from .config import CALL_DATE, ENDPOINT_SILENCE_MS
from .brain import detect_language
from .models import TurnRecord
from .pipeline import CallPipeline
from .providers import make_asr_provider, make_llm_provider, make_tts_provider
from .scenarios import Scenario, load_scenarios
from .storage import Storage, new_call_id
from .tools import ToolRegistry
from .vad import EnergyVad, VadConfig


async def run_ws_session(ws, *, storage: Storage, scenario: Scenario,
                         call_date: str = CALL_DATE, realtime: bool = False) -> None:
    acc = get_account(scenario.account_id)
    call_id = new_call_id("ws")
    started = time.time()
    storage.start_call(call_id, scenario.id, "ws", acc.account_id, started)

    brain = make_llm_provider()
    asr = make_asr_provider(scenario.utterances)
    tts = make_tts_provider(latency_ms=0.0, frame_delay=0.02 if realtime else 0.0)

    async def send_audio(frame: bytes):
        await ws.send(frame)

    pipeline_ref: dict = {}
    tools = ToolRegistry(storage)
    agent = CollectionsAgent(
        call_id=call_id, account=acc, storage=storage, brain=brain, tools=tools,
        call_date=call_date, use_templates=True, language=scenario.language,
    )
    pipeline = CallPipeline(agent, tts, send_audio=send_audio)
    pipeline_ref["p"] = pipeline

    vad = EnergyVad(VadConfig(end_silence_ms=ENDPOINT_SILENCE_MS))
    utterances: asyncio.Queue[str] = asyncio.Queue()
    turns: list[TurnRecord] = []
    turn_ix = 0
    ended = asyncio.Event()

    async def recv_loop():
        try:
            async for msg in ws:
                if isinstance(msg, (bytes, bytearray)):
                    events = vad.push(bytes(msg))
                    if "speech_start" in events:
                        pipeline.caller_speech_started()
                    if "speech_end" in events:
                        res = await asr.finalize(vad.last_utterance)
                        await utterances.put(res.text)
                elif isinstance(msg, str):
                    # optional JSON control: {"type": "utterance", "text": "..."} for scripted clients
                    try:
                        obj = json.loads(msg)
                    except json.JSONDecodeError:
                        continue
                    if obj.get("type") == "utterance":
                        await utterances.put(obj.get("text", ""))
                    elif obj.get("type") == "end":
                        await utterances.put(None)
        except Exception:
            pass

    async def speak_only(text: str, lang: str, template: Optional[str]) -> None:
        nonlocal turn_ix
        if not text:
            return
        await ws.send(json.dumps({"type": "agent_text", "text": text, "template": template,
                                  "language": lang, "caller_turn": turn_ix}))
        await pipeline.speak(text, lang)
        turn_ix += 1

    async def agent_loop():
        nonlocal turn_ix
        opening = await agent.opening()
        await speak_only(opening.say, opening.language, opening.template)
        while not agent.ended:
            text = await utterances.get()
            if text is None:
                break
            caller_turn = turn_ix
            turn_ix += 1
            await ws.send(json.dumps({"type": "caller_text", "text": text}))
            prep = await pipeline.run_cancellable(lambda t=text, c=caller_turn: agent.prepare_turn(t, c))
            if prep is None:
                continue  # aborted by barge-in
            turn = agent.apply_decision(prep)
            turn = await agent.finalize(prep, turn)
            await speak_only(turn.say, turn.language, turn.template)
        await ws.send(json.dumps({"type": "call_end", "outcome": agent.outcome or "no_agreement",
                                  "verified": agent.verified, "call_id": call_id,
                                  "barge_ins": pipeline.metrics["barge_ins"],
                                  "interrupted_speaks": pipeline.metrics["interrupted_speaks"],
                                  "llm_aborts": pipeline.metrics["llm_aborts"]}))
        storage.finish_call(
            call_id, ended_at=time.time(), outcome=agent.outcome or "no_agreement",
            verified=agent.verified, language=agent.language,
            llm_input_tokens=agent.usage_in, llm_output_tokens=agent.usage_out,
            llm_calls=agent.llm_calls, template_turns=agent.template_turns,
            tts_chars=0, duration_s=time.time() - started,
        )
        ended.set()

    recv_task = asyncio.create_task(recv_loop())
    agent_task = asyncio.create_task(agent_loop())
    ended_wait = asyncio.create_task(ended.wait())
    closed_wait = asyncio.create_task(ws.wait_closed())
    try:
        # Leave when the call ends OR the client disconnects. A handler that
        # outlived its connection would hold the websockets server open forever
        # (server shutdown waits for every connection handler to return).
        await asyncio.wait({ended_wait, closed_wait}, return_when=asyncio.FIRST_COMPLETED)
        if ended.is_set():
            await asyncio.sleep(0.05)
            try:
                await ws.close(1000, "call ended")
            except Exception:
                pass
    finally:
        for t in (ended_wait, closed_wait, recv_task, agent_task):
            t.cancel()
        await asyncio.gather(ended_wait, closed_wait, recv_task, agent_task,
                             return_exceptions=True)


async def serve(host: str = "127.0.0.1", port: int = 8765,
                scenario_id: str = "S01_happy_path", storage: Optional[Storage] = None,
                realtime: bool = False) -> None:
    from websockets.asyncio.server import serve as ws_serve

    own = storage is None
    storage = storage or Storage(new_call_id("wsdb") + ".db")
    _, scenarios = load_scenarios()
    scenario = next((s for s in scenarios if s.id == scenario_id), scenarios[0])

    async def handler(ws):
        path = getattr(getattr(ws, "request", None), "path", "/ws/call")
        if not str(path).startswith("/ws/call"):
            await ws.close(1008, "connect to /ws/call")
            return
        await run_ws_session(ws, storage=storage, scenario=scenario, realtime=realtime)

    async with ws_serve(handler, host, port):
        print(f"listening on ws://{host}:{port}/ws/call  (scenario={scenario.id}, realtime={realtime})")
        await asyncio.Future()
