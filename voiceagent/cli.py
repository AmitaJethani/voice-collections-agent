"""Command-line entry points: eval, bench, call, cost, serve."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from .accounts import get_account
from .bench import run_bench
from .config import CALL_DATE, DB_PATH, LatencyConfig, REPORTS_DIR
from .cost import run_cost_lever
from .engine import EngineConfig, run_scenario
from .evalrun import run_evals, write_scorecard
from .latency import format_transcript, format_waterfall
from .scenarios import load_scenarios
from .storage import Storage


def _storage() -> Storage:
    return Storage(DB_PATH)


def cmd_eval(args) -> int:
    storage = _storage()

    async def go():
        call_date, results = await run_evals(storage)
        text = write_scorecard(call_date, results)
        return call_date, results, text

    call_date, results, _ = asyncio.run(go())
    passed = sum(1 for r in results if r.passed)
    print(f"\nEval scorecard: {passed}/{len(results)} scenarios passed -> reports/eval-scorecard.md\n")
    for i, r in enumerate(results, 1):
        status = "PASS" if r.passed else "FAIL"
        line = f"{i:02d} {status}  {r.scenario.id:<32} {r.result.outcome:<22}"
        if r.failing:
            line += "  failing: " + ", ".join(c.assertion for c in r.failing)
        print(line)
    print()
    storage.close()
    return 0 if passed == len(results) else 1


def cmd_bench(args) -> int:
    storage = _storage()
    modes = ("configured", "local") if args.mode == "both" else (args.mode,)

    async def go():
        return await run_bench(n=args.n, modes=modes, storage=storage,
                               concurrency=args.concurrency)

    out = asyncio.run(go())
    print(f"\nBenchmark (n={args.n}/mode) -> reports/latency.md + reports/latency/<mode>/call-XX.json\n")
    for mode, s in out["summaries"].items():
        print(f"[{mode}] turns={s['n_turns']} (LLM {s['n_llm_turns']}, template {s['n_template_turns']})")
        print(f"  TTFB all turns   p50={s['ttfb_all']['p50']:.2f} ms  p95={s['ttfb_all']['p95']:.2f} ms")
        print(f"  TTFB LLM turns   p50={s['ttfb_llm_turns']['p50']:.2f} ms  p95={s['ttfb_llm_turns']['p95']:.2f} ms")
        print(f"  TTFB tpl turns   p50={s['ttfb_template_turns']['p50']:.2f} ms  p95={s['ttfb_template_turns']['p95']:.2f} ms")
        print(f"  ASR p50={s['asr']['p50']:.2f}  LLM p50={s['llm']['p50']:.2f}  TTS p50={s['tts']['p50']:.2f} ms")
    print()
    storage.close()
    return 0


def cmd_call(args) -> int:
    storage = _storage()
    call_date, scenarios = load_scenarios()
    sc = next((s for s in scenarios if s.id == args.scenario), None)
    if sc is None:
        print(f"unknown scenario {args.scenario}; available: {[s.id for s in scenarios]}")
        storage.close()
        return 2
    cfg = EngineConfig(mode=args.mode, latency=LatencyConfig(), use_templates=True,
                       call_id=f"demo-{sc.id}-{args.mode}")
    # Isolated synthetic demo call: an earlier open promise on the account
    # (RT-07) must not block replaying this scenario on the same database.
    storage.reset_promises()

    async def go():
        from .engine import run_barge_in_call
        if sc.kind == "barge_in":
            return await run_barge_in_call(sc, storage=storage, call_date=call_date, config=cfg)
        return await run_scenario(sc, storage=storage, call_date=call_date, config=cfg)

    res = asyncio.run(go())
    transcript = format_transcript(res)
    waterfall = format_waterfall(res)
    print(f"\n=== Scenario {sc.id}: {sc.title} ===")
    print(f"mode={args.mode}  outcome={res.outcome}  verified={res.verified}  "
          f"llm_calls={res.llm_calls}  template_turns={res.template_turns}  "
          f"tokens in/out={res.usage.input_tokens}/{res.usage.output_tokens}")
    if res.guard_blocks:
        print(f"guard_blocks={res.guard_blocks}")
    if res.pipeline_metrics:
        print(f"pipeline_metrics={json.dumps(res.pipeline_metrics)}")
    print("\n--- Transcript ---")
    print(transcript)
    print("\n--- Waterfall (ms, single clock) ---")
    print(waterfall)
    print()
    report = REPORTS_DIR / f"demo-{sc.id}.md"
    report.write_text(
        f"# Demo call — {sc.id}: {sc.title}\n\n"
        f"- mode: `{args.mode}` · outcome: `{res.outcome}` · verified: `{res.verified}`\n"
        f"- LLM calls: {res.llm_calls} · template turns: {res.template_turns} · "
        f"tokens in/out: {res.usage.input_tokens}/{res.usage.output_tokens}\n\n"
        f"## Transcript\n\n```\n{transcript}\n```\n\n"
        f"## Waterfall (ms)\n\n```\n{waterfall}\n```\n",
        encoding="utf-8",
    )
    print(f"Wrote {report}")
    storage.close()
    return 0


def cmd_cost(args) -> int:
    storage = _storage()

    async def go():
        return await run_cost_lever(storage=storage)

    out = asyncio.run(go())
    off, on = out["summary"]["off"], out["summary"]["on"]
    print("\nCost lever (template short-circuit) -> reports/cost.md\n")
    print(f"  before: {off['avg_total_tokens']:.1f} tokens/call, {off['avg_llm_calls']:.2f} LLM calls/call, "
          f"${off['avg_total_cost_usd']:.6f}/call")
    print(f"  after : {on['avg_total_tokens']:.1f} tokens/call, {on['avg_llm_calls']:.2f} LLM calls/call, "
          f"${on['avg_total_cost_usd']:.6f}/call")
    print(f"  saved : {out['saved_tokens_per_call']:.1f} tokens/call, "
          f"${out['saved_cost_per_call']:.6f}/call")
    print()
    storage.close()
    return 0


def cmd_serve(args) -> int:
    from .server import serve
    storage = _storage()
    try:
        asyncio.run(serve(host=args.host, port=args.port, scenario_id=args.scenario,
                          storage=storage, realtime=args.realtime))
    except KeyboardInterrupt:
        pass
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m voiceagent")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("eval", help="run all 25 eval scenarios -> reports/eval-scorecard.md")

    b = sub.add_parser("bench", help="latency benchmark -> reports/latency.md")
    b.add_argument("--n", type=int, default=50)
    b.add_argument("--mode", default="both", choices=["configured", "local", "both"])
    b.add_argument("--concurrency", type=int, default=10)

    c = sub.add_parser("call", help="run one scripted call and print transcript + waterfall")
    c.add_argument("--scenario", default="S01_happy_path")
    c.add_argument("--mode", default="configured", choices=["local", "configured"])

    sub.add_parser("cost", help="template short-circuit cost lever -> reports/cost.md")

    s = sub.add_parser("serve", help="WebSocket server /ws/call (8 kHz PCM16, 20 ms frames)")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--scenario", default="S01_happy_path")
    s.add_argument("--realtime", action="store_true")

    args = parser.parse_args(argv)
    return {
        "eval": cmd_eval,
        "bench": cmd_bench,
        "call": cmd_call,
        "cost": cmd_cost,
        "serve": cmd_serve,
    }[args.cmd](args)
