"""Loopback smoke test for the WebSocket /ws/call server.

Starts the server in-process on a free port, connects a client, sends
speech-burst/ silence PCM16 8 kHz frames for the scenario's caller utterances,
and prints the JSON events + audio frames received.

Usage: python scripts/smoke_ws.py [scenario_id]
"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import websockets

from voiceagent.config import ENDPOINT_SILENCE_MS, FRAME_MS
from voiceagent.providers import silence_frame, speech_frame
from voiceagent.scenarios import load_scenarios
from voiceagent.server import serve
from voiceagent.storage import Storage


async def main(scenario_id: str = "S01_happy_path") -> int:
    _, scenarios = load_scenarios()
    sc = next(s for s in scenarios if s.id == scenario_id)
    port = 18765
    storage = Storage(ROOT / "data" / "smoke_ws.db")
    server_task = asyncio.create_task(serve("127.0.0.1", port, scenario_id, storage=storage))
    await asyncio.sleep(0.3)

    events: list[dict] = []
    audio_frames = 0
    notify = asyncio.Event()
    end_flag = asyncio.Event()

    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/ws/call") as ws:
            async def receiver():
                nonlocal audio_frames
                async for msg in ws:
                    if isinstance(msg, (bytes, bytearray)):
                        audio_frames += 1
                    else:
                        obj = json.loads(msg)
                        events.append(obj)
                        notify.set()
                        if obj.get("type") == "call_end":
                            end_flag.set()

            rtask = asyncio.create_task(receiver())

            async def wait_for_agent_text(prev_count: int, timeout: float = 5.0):
                loop = asyncio.get_event_loop()
                deadline = loop.time() + timeout
                while True:
                    if sum(1 for e in events if e.get("type") == "agent_text") > prev_count:
                        return True
                    if end_flag.is_set():
                        return True
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        return False
                    notify.clear()
                    try:
                        await asyncio.wait_for(notify.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        return False

            await wait_for_agent_text(0)  # greeting

            speech_frames = [speech_frame(i) for i in range(15)]  # 300 ms of speech
            sil_frames = [silence_frame() for _ in range(int(ENDPOINT_SILENCE_MS / FRAME_MS) + 5)]
            for utt in sc.utterances:
                prev = sum(1 for e in events if e.get("type") == "agent_text")
                for f in speech_frames + sil_frames:
                    await ws.send(f)
                    await asyncio.sleep(0.001)
                await wait_for_agent_text(prev)
                if end_flag.is_set():
                    break
            try:
                await asyncio.wait_for(end_flag.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass
            rtask.cancel()
            await asyncio.gather(rtask, return_exceptions=True)
    finally:
        server_task.cancel()
        await asyncio.gather(server_task, return_exceptions=True)
        storage.close()

    print(f"scenario: {sc.id}")
    print(f"audio frames received: {audio_frames}")
    for e in events:
        if e.get("type") == "agent_text":
            print(f"  agent_text [{e.get('template') or 'llm'}]: {e.get('text')[:90]}")
        elif e.get("type") == "caller_text":
            print(f"  caller_text: {e.get('text')[:90]}")
        elif e.get("type") == "call_end":
            print(f"  call_end: outcome={e.get('outcome')} verified={e.get('verified')}")
    assert audio_frames > 100, "no TTS audio received"
    assert any(e.get("type") == "call_end" for e in events), "call did not end"
    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    sid = sys.argv[1] if len(sys.argv) > 1 else "S01_happy_path"
    sys.exit(asyncio.run(main(sid)))
