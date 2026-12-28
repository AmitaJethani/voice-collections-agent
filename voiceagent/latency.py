"""Latency definitions, per-turn math, percentiles, waterfall formatting.

One turn's mono timestamps:
  vad_end_of_speech -> asr_final -> llm_first_token -> tts_first_audio_sent

  ASR hop   = asr_final - vad_end_of_speech
  LLM hop   = llm_first_token - asr_final          (0 when a template skips the LLM)
  TTS hop   = tts_first_audio_sent - llm_first_token
  TTFB      = tts_first_audio_sent - vad_end_of_speech  == ASR + LLM + TTS hops

TTFB is "time to first audio byte" for a turn — NOT the time to a full answer.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .models import CallResult, TurnWaterfall


@dataclass
class TurnLatency:
    turn_index: int
    template: bool
    barge_in: bool
    asr_ms: float
    llm_ms: float
    tts_ms: float
    ttfb_ms: float


def compute_turn_latency(wf: TurnWaterfall) -> Optional[TurnLatency]:
    if wf.vad_end_of_speech is None or wf.tts_first_audio_sent is None or wf.asr_final is None:
        return None
    asr_ms = (wf.asr_final - wf.vad_end_of_speech) * 1000.0
    llm_end = wf.llm_first_token if wf.llm_first_token is not None else wf.asr_final
    llm_ms = max(0.0, (llm_end - wf.asr_final) * 1000.0)
    tts_ms = max(0.0, (wf.tts_first_audio_sent - llm_end) * 1000.0)
    ttfb_ms = (wf.tts_first_audio_sent - wf.vad_end_of_speech) * 1000.0
    return TurnLatency(
        turn_index=wf.turn_index,
        template=wf.template,
        barge_in=wf.barge_in,
        asr_ms=asr_ms,
        llm_ms=llm_ms,
        tts_ms=tts_ms,
        ttfb_ms=ttfb_ms,
    )


def compute_call_latencies(result: CallResult) -> list[TurnLatency]:
    out: list[TurnLatency] = []
    for wf in result.waterfalls:
        tl = compute_turn_latency(wf)
        if tl is not None:
            out.append(tl)
    return out


def percentile(values: list[float], q: float) -> float:
    """Linear-interpolation percentile (same convention as numpy)."""
    if not values:
        return 0.0
    vs = sorted(values)
    if len(vs) == 1:
        return vs[0]
    rank = (q / 100.0) * (len(vs) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(vs) - 1)
    frac = rank - lo
    return vs[lo] + (vs[hi] - vs[lo]) * frac


def summarize(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "p50": 0.0, "p95": 0.0, "min": 0.0, "max": 0.0, "mean": 0.0}
    return {
        "n": len(values),
        "p50": percentile(values, 50),
        "p95": percentile(values, 95),
        "min": min(values),
        "max": max(values),
        "mean": sum(values) / len(values),
    }


def format_transcript(result: CallResult) -> str:
    lines: list[str] = []
    for t in result.turns:
        if t.ignored:
            lines.append(f"[system] ({t.text})")
            continue
        who = {"caller": "CALLER", "agent": "AGENT ", "system": "SYSTEM"}.get(t.role, t.role.upper())
        tags = []
        if t.template:
            tags.append(f"template:{t.template}")
        if t.role == "agent":
            tags.append(t.language)
        tag = f"  [{' '.join(tags)}]" if tags else ""
        lines.append(f"{who}{tag}: {t.text}")
    for tc in result.tool_calls:
        status = "ok" if tc.ok else f"ERROR {tc.error_code}"
        lines.append(f"  tool {tc.name}({tc.args}) -> {status}")
    return "\n".join(lines)


def format_waterfall(result: CallResult, *, include_opening: bool = False) -> str:
    rows = []
    for tl in compute_call_latencies(result):
        rows.append(
            f"turn {tl.turn_index:>2} | ASR {tl.asr_ms:7.2f} ms | LLM {tl.llm_ms:7.2f} ms | "
            f"TTS {tl.tts_ms:7.2f} ms | TTFB {tl.ttfb_ms:7.2f} ms | "
            f"{'template' if tl.template else 'llm     '}{' | BARGE-IN' if tl.barge_in else ''}"
        )
    return "\n".join(rows) if rows else "(no waterfall rows)"
