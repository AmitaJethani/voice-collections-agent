"""Provider adapters: simulate (default, tested) + real skeletons (NOT TESTED).

Environment variables read by the real adapters:
  ASR_PROVIDER=simulate|deepgram      DEEPGRAM_API_KEY
  LLM_PROVIDER=simulate|openai        OPENAI_API_KEY, OPENAI_BASE_URL, OPENAI_MODEL
  TTS_PROVIDER=simulate|elevenlabs|cartesia   ELEVENLABS_API_KEY / CARTESIA_API_KEY

Nothing here makes a network call in tests, evals or the default demo. The
real-provider classes are thin, clearly-labelled NOT TESTED HTTP clients.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
from dataclasses import dataclass
from typing import AsyncIterator, Optional

import numpy as np

from .config import FRAME_BYTES, FRAME_MS, SAMPLE_RATE


class ProviderNotConfigured(RuntimeError):
    pass


# --------------------------------------------------------------- simulated TTS

def frames_for_text(text: str) -> int:
    """Spoken length model: ~2.5 frames (50 ms) per character, 4..400 frames."""
    return max(4, min(400, math.ceil(len(text) * 2.5)))


def _build_frame_pool(n: int = 8, samples: int = SAMPLE_RATE * FRAME_MS // 1000) -> list[bytes]:
    t = np.arange(samples) / SAMPLE_RATE
    pool = []
    for i in range(n):
        freq = 280 + 20 * i
        wave = 0.22 * np.sin(2 * np.pi * freq * t + i * 0.3)
        env = np.hanning(samples)
        pcm = (wave * env * 32767).astype("<i2")
        pool.append(pcm.tobytes())
    return pool


_FRAME_POOL = _build_frame_pool()


def speech_frame(i: int) -> bytes:
    return _FRAME_POOL[i % len(_FRAME_POOL)]


def silence_frame() -> bytes:
    return b"\x00" * FRAME_BYTES


class SimulatedTTS:
    """Streams 20 ms PCM16 frames (8 kHz mono) with an optional configured
    TTFB delay. Reused frame pool keeps synthesis cheap and deterministic."""

    name = "simulate"

    def __init__(self, latency_ms: float = 0.0, frame_delay: float = 0.0):
        self.latency_ms = latency_ms
        self.frame_delay = frame_delay

    async def stream(self, text: str, lang: str = "en") -> AsyncIterator[bytes]:
        if self.latency_ms:
            await asyncio.sleep(self.latency_ms / 1000.0)
        n = frames_for_text(text)
        for i in range(n):
            yield speech_frame(i)
            if self.frame_delay:
                await asyncio.sleep(self.frame_delay)

    async def synthesize(self, text: str, lang: str = "en") -> bytes:
        return b"".join([f async for f in self.stream(text, lang)])


# --------------------------------------------------------------- simulated ASR

@dataclass
class ASRResult:
    text: str
    confidence: float = 0.95


class SimulatedASR:
    """Replays the scenario's scripted caller utterances as ASR finals."""

    name = "simulate"

    def __init__(self, scripted_transcripts: Optional[list[str]] = None, latency_ms: float = 0.0):
        self.scripted = list(scripted_transcripts or [])
        self.latency_ms = latency_ms
        self._idx = 0

    async def finalize(self, audio: bytes) -> ASRResult:
        if self.latency_ms:
            await asyncio.sleep(self.latency_ms / 1000.0)
        if self._idx < len(self.scripted):
            text = self.scripted[self._idx]
            self._idx += 1
        else:
            text = ""
        return ASRResult(text=text)


# ------------------------------------------------------------- real adapters
# Everything below is NOT TESTED against live providers (no keys in sandbox).

class DeepgramASR:
    """NOT TESTED. Prerecorded REST call per utterance (8 kHz linear16 WAV/PCM)."""

    name = "deepgram"

    def __init__(self):
        key = os.environ.get("DEEPGRAM_API_KEY")
        if not key:
            raise ProviderNotConfigured(
                "DEEPGRAM_API_KEY is not set; set ASR_PROVIDER=simulate (default) or provide the key."
            )
        self._key = key

    async def finalize(self, audio: bytes) -> ASRResult:
        import aiohttp

        url = (
            "https://api.deepgram.com/v1/listen?model=nova-2&language=en&encoding=linear16"
            f"&sample_rate={SAMPLE_RATE}&channels=1"
        )
        headers = {"Authorization": f"Token {self._key}", "Content-Type": "audio/raw"}
        async with aiohttp.ClientSession() as s:
            async with s.post(url, data=audio, headers=headers) as r:
                r.raise_for_status()
                data = await r.json()
        alt = data["results"]["channels"][0]["alternatives"][0]
        return ASRResult(text=alt.get("transcript", ""), confidence=float(alt.get("confidence", 0.0)))


class OpenAICompatibleLLM:
    """NOT TESTED. Chat-completions client; JSON-mode returns intent/slots/reply."""

    name = "openai"

    def __init__(self):
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ProviderNotConfigured(
                "OPENAI_API_KEY is not set; set LLM_PROVIDER=simulate (default) or provide the key."
            )
        self._key = key
        self._base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        self._model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")

    async def _chat(self, messages: list[dict], json_mode: bool = False) -> tuple[str, dict]:
        import aiohttp

        body = {"model": self._model, "messages": messages, "temperature": 0.2}
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        async with aiohttp.ClientSession() as s:
            async with s.post(f"{self._base}/chat/completions", json=body, headers=headers) as r:
                r.raise_for_status()
                data = await r.json()
        text = data["choices"][0]["message"]["content"] or ""
        usage = data.get("usage", {})
        return text, {"prompt_tokens": usage.get("prompt_tokens", 0),
                      "completion_tokens": usage.get("completion_tokens", 0)}

    async def step(self, req):
        from .brain import BrainResponse
        from .models import TokenUsage

        msgs = [{"role": "system", "content": req.system_prompt}]
        for m in req.messages:
            msgs.append({"role": "assistant" if m["role"] == "assistant" else "user", "content": m["text"]})
        msgs.append({
            "role": "system",
            "content": (
                "Return JSON: {\"intent\": one of [provide_facts, ask_balance, request_link, "
                "promise_to_pay, dispute, request_human, wrong_number, request_callback, hostile, "
                "silence, confirm, goodbye, unclear], \"slots\": {amount_cents?, date_iso?, "
                "callback_at?}, \"reply\": short spoken reply in the caller's language}."
            ),
        })
        text, usage = await self._chat(msgs, json_mode=True)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {"intent": "unclear", "slots": {}, "reply": text}
        return BrainResponse(
            intent=parsed.get("intent", "unclear"),
            slots=parsed.get("slots", {}) or {},
            text=parsed.get("reply", ""),
            usage=TokenUsage(usage["prompt_tokens"], usage["completion_tokens"]),
        )

    async def compose(self, req):
        from .brain import BrainResponse
        from .models import TokenUsage

        msgs = [{"role": "system", "content": req.system_prompt}]
        for m in req.messages:
            msgs.append({"role": "assistant" if m["role"] == "assistant" else "user", "content": m["text"]})
        msgs.append({"role": "system", "content": f"Say the {req.template_kind} line for the caller, in {req.language}."})
        text, usage = await self._chat(msgs)
        return BrainResponse("template", {}, text, TokenUsage(usage["prompt_tokens"], usage["completion_tokens"]))


class ElevenLabsTTS:
    """NOT TESTED. PCM16 8 kHz output requested via output_format=pcm_8000."""

    name = "elevenlabs"

    def __init__(self):
        key = os.environ.get("ELEVENLABS_API_KEY")
        if not key:
            raise ProviderNotConfigured(
                "ELEVENLABS_API_KEY is not set; set TTS_PROVIDER=simulate (default) or provide the key."
            )
        self._key = key
        self._voice = os.environ.get("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM")

    async def stream(self, text: str, lang: str = "en") -> AsyncIterator[bytes]:
        import aiohttp

        url = f"https://api.elevenlabs.io/v1/text-to-speech/{self._voice}?output_format=pcm_8000"
        headers = {"xi-api-key": self._key, "Content-Type": "application/json"}
        body = {"text": text, "model_id": "eleven_turbo_v2_5", "language_code": lang}
        async with aiohttp.ClientSession() as s:
            async with s.post(url, json=body, headers=headers) as r:
                r.raise_for_status()
                pcm = await r.read()
        for i in range(0, len(pcm), FRAME_BYTES):
            yield pcm[i:i + FRAME_BYTES]


class CartesiaTTS:
    """NOT TESTED. Raw pcm_s16le at 8 kHz."""

    name = "cartesia"

    def __init__(self):
        key = os.environ.get("CARTESIA_API_KEY")
        if not key:
            raise ProviderNotConfigured(
                "CARTESIA_API_KEY is not set; set TTS_PROVIDER=simulate (default) or provide the key."
            )
        self._key = key
        self._voice = os.environ.get("CARTESIA_VOICE_ID", "f786b574-daa5-4673-aa0c-cbe3e8534c02")

    async def stream(self, text: str, lang: str = "en") -> AsyncIterator[bytes]:
        import aiohttp

        url = "https://api.cartesia.ai/tts/bytes"
        headers = {"X-API-Key": self._key, "Cartesia-Version": "2024-11-13", "Content-Type": "application/json"}
        body = {
            "model_id": "sonic-2",
            "transcript": text,
            "voice": {"mode": "id", "id": self._voice},
            "language": lang,
            "output_format": {"container": "raw", "encoding": "pcm_s16le", "sample_rate": SAMPLE_RATE},
        }
        async with aiohttp.ClientSession() as s:
            async with s.post(url, json=body, headers=headers) as r:
                r.raise_for_status()
                pcm = await r.read()
        for i in range(0, len(pcm), FRAME_BYTES):
            yield pcm[i:i + FRAME_BYTES]


# ----------------------------------------------------------------- factories

def make_tts_provider(name: Optional[str] = None, latency_ms: float = 0.0, frame_delay: float = 0.0):
    name = (name or os.environ.get("TTS_PROVIDER", "simulate")).lower()
    if name == "simulate":
        return SimulatedTTS(latency_ms=latency_ms, frame_delay=frame_delay)
    if name == "elevenlabs":
        return ElevenLabsTTS()
    if name == "cartesia":
        return CartesiaTTS()
    raise ValueError(f"unknown TTS_PROVIDER: {name}")


def make_asr_provider(scripted: Optional[list[str]] = None, name: Optional[str] = None,
                      latency_ms: float = 0.0):
    name = (name or os.environ.get("ASR_PROVIDER", "simulate")).lower()
    if name == "simulate":
        return SimulatedASR(scripted, latency_ms=latency_ms)
    if name == "deepgram":
        return DeepgramASR()
    raise ValueError(f"unknown ASR_PROVIDER: {name}")


def make_llm_provider(name: Optional[str] = None, turn_delays_ms: Optional[dict[int, float]] = None):
    name = (name or os.environ.get("LLM_PROVIDER", "simulate")).lower()
    if name == "simulate":
        from .brain import SimulateBrain
        return SimulateBrain(turn_delays_ms=turn_delays_ms)
    if name == "openai":
        return OpenAICompatibleLLM()
    raise ValueError(f"unknown LLM_PROVIDER: {name}")
