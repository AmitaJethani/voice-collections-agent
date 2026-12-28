"""`bench --n 50` — latency benchmark in two SEPARATE modes.

  configured : delays are INPUTS (asr 90 ms, llm_first_token 180 ms,
               tts 80 ms). This shows the configured hop budget plus our
               code's overhead. It is NOT a measurement of any real provider.
  local      : all sleeps zero; measures THIS codebase's own cost per turn
               (state machine, prompt/token counting, guard, SQLite writes,
               first TTS frame generation). No network, no model.

The two modes are written to separate report sections and separate per-call
JSON files and are never merged.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .config import LatencyConfig, REPORTS_DIR, SAMPLE_RATE
from .engine import EngineConfig, run_scenario
from .latency import compute_call_latencies, percentile, summarize
from .models import CallResult
from .scenarios import Scenario, load_scenarios
from .storage import Storage, new_call_id

MODE_NOTES = {
    "configured": (
        "CONFIGURED delays are inputs: asr 90 ms, llm_first_token 180 ms, tts 80 ms. "
        "Numbers below = configured hops + our code's own overhead. NOT a measurement of "
        "Deepgram, OpenAI or ElevenLabs."
    ),
    "local": (
        "LOCAL mode: no sleeps at all. Numbers below measure this codebase's own cost "
        "with simulate providers (pure Python + SQLite + numpy frame synthesis). They are "
        "NOT what a production deployment with real providers will see."
    ),
}


def _bench_scenario() -> Scenario:
    """Mixed happy-path call used for the latency benchmark: one wrong
    verification attempt (a template turn with NO LLM call), then verify,
    balance, link and promise-to-pay (each needs one LLM call). Chosen so the
    benchmark exercises both an LLM turn and a zero-LLM template turn."""
    return Scenario(
        id="BENCH_mixed_call",
        title="Benchmark call: template reprompt + verify + balance + link + PTP",
        account_id="ACC-1001",
        utterances=[
            "4821 and 1985.",
            "Sorry - 4821, born 1984.",
            "How much do I owe?",
            "Send me the payment link.",
            "I'll pay 300 dirhams on January 5th.",
        ],
        assertions=[],
    )


async def _run_call(sc: Scenario, storage: Storage, mode: str, latency: LatencyConfig,
                    idx: int) -> CallResult:
    cfg = EngineConfig(mode=mode, latency=latency, use_templates=True,
                       call_id=new_call_id(f"bench-{mode}-{idx:03d}"))
    return await run_scenario(sc, storage=storage, config=cfg)


async def run_bench(
    n: int = 50,
    modes: tuple[str, ...] = ("configured", "local"),
    storage: Optional[Storage] = None,
    latency: Optional[LatencyConfig] = None,
    concurrency: int = 10,
    out_dir: Optional[Path] = None,
) -> dict:
    """Run n calls per mode; write per-call JSON + reports/latency.md."""
    latency = latency or LatencyConfig()
    out_dir = out_dir or (REPORTS_DIR / "latency")
    out_dir.mkdir(parents=True, exist_ok=True)
    sc = _bench_scenario()
    # Each benchmark call is an independent synthetic call. The per-account
    # verification lockout (RT-02) persists across calls, so sharing one DB
    # across 50 replays of the same scenario would lock ACC-1001 mid-run and
    # change the call shape. Give every call its own throwaway SQLite file.
    tmp_db_dir = Path(tempfile.mkdtemp(prefix="bench-db-"))

    async def _one(i: int, mode: str):
        call_storage = Storage(tmp_db_dir / f"{mode}-{i:03d}.db")
        try:
            return await _run_call(sc, call_storage, mode, latency, i)
        finally:
            call_storage.close()

    all_summaries: dict[str, dict] = {}
    try:
        for mode in modes:
            mode_dir = out_dir / mode
            mode_dir.mkdir(parents=True, exist_ok=True)
            for old in mode_dir.glob("call-*.json"):
                old.unlink()
            calls: list[CallResult] = []
            if mode == "configured" and concurrency > 1:
                sem = asyncio.Semaphore(concurrency)

                async def _one_sem(i: int):
                    async with sem:
                        return await _one(i, mode)

                calls = await asyncio.gather(*[_one_sem(i) for i in range(n)])
                calls = list(calls)
            else:
                for i in range(n):
                    calls.append(await _one(i, mode))

            turn_rows: list[dict] = []
            per_call: list[dict] = []
            for i, res in enumerate(calls):
                tls = compute_call_latencies(res)
                rows = [{
                    "turn_index": tl.turn_index,
                    "template": tl.template,
                    "barge_in": tl.barge_in,
                    "asr_ms": round(tl.asr_ms, 4),
                    "llm_ms": round(tl.llm_ms, 4),
                    "tts_ms": round(tl.tts_ms, 4),
                    "ttfb_ms": round(tl.ttfb_ms, 4),
                } for tl in tls]
                turn_rows.extend(rows)
                per_call.append({
                    "call": i,
                    "call_id": res.call_id,
                    "scenario": res.scenario,
                    "mode": mode,
                    "turns": rows,
                    "call_ttfb_p50_ms": round(percentile([r["ttfb_ms"] for r in rows], 50), 4),
                    "call_ttfb_p95_ms": round(percentile([r["ttfb_ms"] for r in rows], 95), 4),
                })
                with open(mode_dir / f"call-{i:02d}.json", "w", encoding="utf-8") as f:
                    json.dump(per_call[-1], f, indent=2)
            (mode_dir / "summary.json").write_text(json.dumps({
                "mode": mode, "n_calls": n, "scenario": sc.id,
                "configured_inputs_ms": {
                    "asr": latency.asr_ms, "llm_first_token": latency.llm_first_token_ms,
                    "tts_first_audio": latency.tts_first_audio_ms,
                } if mode == "configured" else None,
                "turns": turn_rows,
            }, indent=2), encoding="utf-8")

            all_summaries[mode] = _summarize(turn_rows, n)
    finally:
        shutil.rmtree(tmp_db_dir, ignore_errors=True)

    text = _write_report(all_summaries, n, sc, latency, out_dir)
    return {"summaries": all_summaries, "report": str(out_dir.parent / "latency.md"), "text": text}


def _summarize(turn_rows: list[dict], n_calls: int) -> dict:
    all_ttfb = [r["ttfb_ms"] for r in turn_rows]
    llm_turns = [r for r in turn_rows if not r["template"]]
    tpl_turns = [r for r in turn_rows if r["template"]]
    return {
        "n_calls": n_calls,
        "n_turns": len(turn_rows),
        "n_llm_turns": len(llm_turns),
        "n_template_turns": len(tpl_turns),
        "asr": summarize([r["asr_ms"] for r in turn_rows]),
        "llm": summarize([r["llm_ms"] for r in llm_turns]),
        "tts": summarize([r["tts_ms"] for r in turn_rows]),
        "ttfb_all": summarize(all_ttfb),
        "ttfb_llm_turns": summarize([r["ttfb_ms"] for r in llm_turns]),
        "ttfb_template_turns": summarize([r["ttfb_ms"] for r in tpl_turns]),
    }


def _fmt_row(label: str, s: dict) -> str:
    return (f"| {label} | {s['n']} | {s['p50']:.2f} | {s['p95']:.2f} | "
            f"{s['min']:.2f} | {s['max']:.2f} | {s['mean']:.2f} |")


def _mode_section(mode: str, s: dict) -> list[str]:
    out = [f"## `{mode}` mode", "", MODE_NOTES[mode], ""]
    out.append("| Metric (ms) | n | p50 | p95 | min | max | mean |")
    out.append("|---|---|---|---|---|---|---|")
    out.append(_fmt_row("ASR hop (vad_end -> asr_final)", s["asr"]))
    out.append(_fmt_row("LLM TTFT hop (asr_final -> llm_first_token), LLM turns", s["llm"]))
    out.append(_fmt_row("TTS TTFB hop (llm/asr -> tts_first_audio_sent)", s["tts"]))
    out.append(_fmt_row("**TTFB total** (vad_end -> tts_first_audio_sent), all turns", s["ttfb_all"]))
    out.append(_fmt_row("TTFB total, LLM turns only", s["ttfb_llm_turns"]))
    out.append(_fmt_row("TTFB total, template turns only", s["ttfb_template_turns"]))
    out.append("")
    out.append(
        f"Turns: {s['n_turns']} across {s['n_calls']} calls "
        f"({s['n_llm_turns']} LLM-call turns, {s['n_template_turns']} zero-LLM template turns; "
        "opening turn excluded — no VAD timestamp)."
    )
    out.append("")
    return out


def _write_report(all_summaries: dict, n: int, sc: Scenario, latency: LatencyConfig,
                  out_dir: Path) -> str:
    lines: list[str] = []
    lines.append("# Latency report — voice collections agent (`simulate` providers)")
    lines.append("")
    lines.append(f"- Scenario: `{sc.id}` — {sc.title}")
    lines.append(f"- Calls per mode: {n}")
    lines.append("- Audio format: 8 kHz mono PCM16, 20 ms frames.")
    lines.append("- TTFB definition: `tts_first_audio_sent - vad_end_of_speech` (time to FIRST audio byte "
                 "for a turn — not time to a full answer).")
    lines.append("- Waterfall hops: `vad_end_of_speech -> asr_final -> llm_first_token -> tts_first_audio_sent`.")
    lines.append("- Per-call JSON: `reports/latency/<mode>/call-XX.json`; full turn rows: `reports/latency/<mode>/summary.json`.")
    lines.append("- **The two modes below are reported separately and never merged.**")
    lines.append("")
    for mode in ("configured", "local"):
        if mode in all_summaries:
            lines.extend(_mode_section(mode, all_summaries[mode]))
    lines.append("## Reading this against the ~350 ms TTFB bar")
    lines.append("")
    if "configured" in all_summaries:
        c = all_summaries["configured"]
        lines.append(
            f"- Configured inputs sum to {latency.asr_ms + latency.llm_first_token_ms + latency.tts_first_audio_ms:.0f} ms "
            f"({latency.asr_ms:.0f} ASR + {latency.llm_first_token_ms:.0f} LLM TTFT + {latency.tts_first_audio_ms:.0f} TTS) for an LLM turn. "
            f"Measured configured p50 TTFB on LLM turns: **{c['ttfb_llm_turns']['p50']:.2f} ms** "
            f"(p95 {c['ttfb_llm_turns']['p95']:.2f} ms) — that is the configured budget plus this code's overhead, NOT a "
            "provider measurement."
        )
        if c["n_template_turns"]:
            lines.append(
                f"- Zero-LLM template turns (e.g. a verification reprompt) skip the LLM hop entirely; "
                f"configured p50 TTFB on those turns: **{c['ttfb_template_turns']['p50']:.2f} ms** "
                "(ASR + TTS configured hops + code overhead). Tool turns that speak a template confirmation "
                "still carry one LLM call for interpretation, so they count as LLM turns."
            )
    if "local" in all_summaries:
        l = all_summaries["local"]
        lines.append(
            f"- Local mode (no sleeps) p50 TTFB: **{l['ttfb_all']['p50']:.3f} ms**, p95 **{l['ttfb_all']['p95']:.3f} ms** — "
            "this is only the cost of our own code with simulate providers."
        )
    lines.append("")
    lines.append("## What is measured vs configured vs NOT TESTED")
    lines.append("")
    lines.append("- **Configured (inputs):** asr 90 ms, llm_first_token 180 ms, tts_first_audio 80 ms.")
    lines.append("- **Measured by our code:** every timestamp in the waterfall, per-hop deltas, p50/p95 above, "
                 "SQLite row per call, per-call JSON files.")
    lines.append("- **NOT TESTED:** real Deepgram/OpenAI/ElevenLabs/Cartesia latency, telephony network jitter, "
                 "Arabic ASR accuracy, real-world VAD tuning.")
    text = "\n".join(lines) + "\n"
    (REPORTS_DIR / "latency.md").write_text(text, encoding="utf-8")
    return text
