"""Loopback smoke tests for the WebSocket /ws/call server.

Starts the server in-process on a free port, connects a client, sends
speech-burst/silence PCM16 8 kHz frames for the scenario's caller utterances,
and prints the JSON events + audio frames received.

  python scripts/smoke_ws.py                 # normal scripted call
  python scripts/smoke_ws.py --barge-in      # caller interrupts while the
                                             # agent is still speaking the greeting

With --barge-in the server runs in realtime pacing (20 ms per outgoing frame),
so the client can start talking over the greeting; the call must still finish
with an agreement and the call_end event must report at least one barge-in and
one interrupted speech.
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


async def main(scenario_id: str = "S01_happy_path", barge_in: bool = False) -> int:
    _, scenarios = load_scenarios()
    sc = next(s for s in scenarios if s.id == scenario_id)
    port = 18765 if not barge_in else 18766
    storage = Storage(ROOT / "data" / "smoke_ws.db")
    # Isolated synthetic smoke call: clear any open promise from a previous
    # smoke run (RT-07) so S01 can log its promise again on the same DB.
    storage.reset_promises()
    server_task = asyncio.create_task(serve("127.0.0.1", port, scenario_id, storage=storage,
                                            realtime=barge_in))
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

            async def wait_for_agent_text(prev_count: int, timeout: float = 15.0):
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

            await wait_for_agent_text(0)  # greeting has started

            speech_frames = [speech_frame(i) for i in range(15)]  # 300 ms of speech
            sil_frames = [silence_frame() for _ in range(int(ENDPOINT_SILENCE_MS / FRAME_MS) + 5)]

            async def send_burst():
                for f in speech_frames + sil_frames:
                    await ws.send(f)
                    await asyncio.sleep(0.001)

            if barge_in:
                # speak over the greeting while it is still streaming
                await asyncio.sleep(0.15)
                prev = sum(1 for e in events if e.get("type") == "agent_text")
                await send_burst()          # -> barge-in + first caller utterance
                await wait_for_agent_text(prev)
                remaining = sc.utterances[1:]
            else:
                remaining = sc.utterances

            for utt in remaining:
                prev = sum(1 for e in events if e.get("type") == "agent_text")
                await send_burst()
                await wait_for_agent_text(prev)
                if end_flag.is_set():
                    break
            try:
                # The closing line streams in realtime (~5.7 s of audio).
                # Windows timer granularity (~15.6 ms) rounds the 20 ms frame
                # sleep up to ~31 ms, so allow ~2x plus headroom.
                await asyncio.wait_for(end_flag.wait(), timeout=30.0)
            except asyncio.TimeoutError:
                pass
            rtask.cancel()
            await asyncio.gather(rtask, return_exceptions=True)
    finally:
        server_task.cancel()
        try:
            await asyncio.wait_for(asyncio.gather(server_task, return_exceptions=True),
                                   timeout=10.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
        storage.close()

    print(f"scenario: {sc.id}  barge_in={barge_in}")
    print(f"audio frames received: {audio_frames}")
    for e in events:
        if e.get("type") == "agent_text":
            print(f"  agent_text [{e.get('template') or 'llm'}]: {e.get('text')[:90]}")
        elif e.get("type") == "caller_text":
            print(f"  caller_text: {e.get('text')[:90]}")
        elif e.get("type") == "call_end":
            print(f"  call_end: outcome={e.get('outcome')} verified={e.get('verified')} "
                  f"barge_ins={e.get('barge_ins')} interrupted_speaks={e.get('interrupted_speaks')}")
    ends = [e for e in events if e.get("type") == "call_end"]
    assert audio_frames > 100, "no TTS audio received"
    assert ends, "call did not end"
    assert ends[0].get("outcome") == "agreement_logged", f"unexpected outcome: {ends[0].get('outcome')}"
    if barge_in:
        assert ends[0].get("barge_ins", 0) >= 1, "no barge-in observed"
        assert ends[0].get("interrupted_speaks", 0) >= 1, "greeting speech was not interrupted"
    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    sid = args[0] if args else "S01_happy_path"
    sys.exit(asyncio.run(main(sid, barge_in="--barge-in" in sys.argv)))
