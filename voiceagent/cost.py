"""Cost model + the one measured lever: template short-circuit.

For every scenario we run the call twice with the SAME code:
  lever OFF (use_templates=False): greeting, verification prompt, link
      confirmation and closing lines are produced by an LLM call.
  lever ON  (use_templates=True):  those turns are spoken from templates with
      NO LLM call (zero tokens).

Token counts come from `tokenizer.count_tokens` (approx., labelled in the
report). Prices come from `config.PRICES` and are ILLUSTRATIVE.
ASR/TTS costs use the simulate TTS length model for audio duration (input,
not measurement) — the lever's effect is on LLM tokens, not on audio.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from .config import CALL_DATE, PRICES, REPORTS_DIR, PriceTable
from .engine import EngineConfig, run_barge_in_call, run_scenario
from .providers import frames_for_text
from .scenarios import Scenario, load_scenarios
from .storage import Storage, new_call_id


def _audio_seconds(scenario: Scenario, result) -> float:
    """Simulated audio duration (agent + caller) from the TTS length model."""
    frames = sum(frames_for_text(t.text) for t in result.turns if t.role in ("agent", "caller"))
    return frames * 0.02


def _call_costs(result, scenario: Scenario, prices: PriceTable) -> dict:
    in_tok = sum(t.input_tokens for t in result.turns if t.role == "agent")
    out_tok = sum(t.output_tokens for t in result.turns if t.role == "agent")
    llm_calls = sum(1 for t in result.turns if t.role == "agent" and (t.input_tokens or t.output_tokens))
    tts_chars = sum(len(t.text) for t in result.turns if t.role == "agent")
    audio_s = _audio_seconds(scenario, result)
    llm_cost = (in_tok / 1e6) * prices.llm_input_usd_per_mtok + (out_tok / 1e6) * prices.llm_output_usd_per_mtok
    asr_cost = (audio_s / 60.0) * prices.asr_usd_per_minute
    tts_cost = (tts_chars / 1000.0) * prices.tts_usd_per_1k_chars
    return {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": in_tok + out_tok,
        "llm_calls": llm_calls,
        "template_turns": sum(1 for t in result.turns if t.role == "agent" and t.template),
        "tts_chars": tts_chars,
        "audio_seconds": audio_s,
        "llm_cost_usd": llm_cost,
        "asr_cost_usd": asr_cost,
        "tts_cost_usd": tts_cost,
        "total_cost_usd": llm_cost + asr_cost + tts_cost,
    }


async def run_cost_lever(storage: Optional[Storage] = None,
                         prices: Optional[PriceTable] = None) -> dict:
    prices = prices or PRICES
    own_storage = storage is None
    storage = storage or Storage(new_call_id("costdb") + ".db")
    call_date, scenarios = load_scenarios()

    runs: dict[str, list[dict]] = {"off": [], "on": []}
    per_kind_tokens: dict[str, dict] = {}

    for sc in scenarios:
        for lever, use_templates in (("off", False), ("on", True)):
            # isolated synthetic call: clear per-account verification lockout
            # (RT-02) and open-promise state (RT-07)
            storage.reset_verification_attempts()
            storage.reset_promises()
            cfg = EngineConfig(mode="local", use_templates=use_templates,
                               call_id=new_call_id(f"cost-{lever}-{sc.id}"))
            if sc.kind == "barge_in":
                res = await run_barge_in_call(sc, storage=storage, call_date=call_date, config=cfg)
            else:
                res = await run_scenario(sc, storage=storage, call_date=call_date, config=cfg)
            costs = _call_costs(res, sc, prices)
            costs["scenario"] = sc.id
            costs["outcome"] = res.outcome
            runs[lever].append(costs)
            if lever == "off":
                for t in res.turns:
                    if t.role == "agent" and t.compose_kind and (t.input_tokens or t.output_tokens):
                        k = per_kind_tokens.setdefault(t.compose_kind, {"calls": 0, "input": 0, "output": 0})
                        k["calls"] += 1
                        k["input"] += t.input_tokens
                        k["output"] += t.output_tokens

    n = len(scenarios)
    summary = {}
    for lever in ("off", "on"):
        rows = runs[lever]
        summary[lever] = {
            "scenarios": n,
            "avg_input_tokens": sum(r["input_tokens"] for r in rows) / n,
            "avg_output_tokens": sum(r["output_tokens"] for r in rows) / n,
            "avg_total_tokens": sum(r["total_tokens"] for r in rows) / n,
            "avg_llm_calls": sum(r["llm_calls"] for r in rows) / n,
            "avg_template_turns": sum(r["template_turns"] for r in rows) / n,
            "avg_llm_cost_usd": sum(r["llm_cost_usd"] for r in rows) / n,
            "avg_asr_cost_usd": sum(r["asr_cost_usd"] for r in rows) / n,
            "avg_tts_cost_usd": sum(r["tts_cost_usd"] for r in rows) / n,
            "avg_total_cost_usd": sum(r["total_cost_usd"] for r in rows) / n,
            "total_cost_usd": sum(r["total_cost_usd"] for r in rows),
            "total_llm_cost_usd": sum(r["llm_cost_usd"] for r in rows),
        }
    saved_tokens = summary["off"]["avg_total_tokens"] - summary["on"]["avg_total_tokens"]
    saved_cost = summary["off"]["avg_total_cost_usd"] - summary["on"]["avg_total_cost_usd"]
    saved_llm_cost = summary["off"]["avg_llm_cost_usd"] - summary["on"]["avg_llm_cost_usd"]
    saved_calls = summary["off"]["avg_llm_calls"] - summary["on"]["avg_llm_calls"]

    text = _write_cost_report(prices, summary, per_kind_tokens, saved_tokens, saved_cost,
                              saved_llm_cost, saved_calls, runs)
    if own_storage:
        storage.close()
    return {
        "summary": summary,
        "per_kind": per_kind_tokens,
        "saved_tokens_per_call": saved_tokens,
        "saved_cost_per_call": saved_cost,
        "report": str(REPORTS_DIR / "cost.md"),
        "text": text,
    }


def _write_cost_report(prices: PriceTable, summary: dict, per_kind: dict, saved_tokens: float,
                       saved_cost: float, saved_llm_cost: float, saved_calls: float,
                       runs: dict) -> str:
    lines: list[str] = []
    lines.append("# Cost report — token counts per call and the template short-circuit lever")
    lines.append("")
    lines.append("All token counts are **measured on our own prompt/completion text** by an approximate "
                 "tokenizer (`tokenizer.count_tokens`: regex word/punctuation pieces × 1.3). Absolute counts "
                 "are approximate; the before/after comparison is like-for-like on the same code path.")
    lines.append("")
    lines.append("## Price table — ILLUSTRATIVE, edit before trusting")
    lines.append("")
    lines.append(f"_{prices.label}_")
    lines.append("")
    lines.append("| Item | Price |")
    lines.append("|---|---|")
    lines.append(f"| LLM input | ${prices.llm_input_usd_per_mtok:.2f} / 1M tokens |")
    lines.append(f"| LLM output | ${prices.llm_output_usd_per_mtok:.2f} / 1M tokens |")
    lines.append(f"| ASR | ${prices.asr_usd_per_minute:.4f} / min (audio duration from simulate length model) |")
    lines.append(f"| TTS | ${prices.tts_usd_per_1k_chars:.3f} / 1K chars |")
    lines.append("")
    lines.append("## Lever: template short-circuit (before / after)")
    lines.append("")
    lines.append("Templates (ADR-003): greeting, verification prompt, link confirmation, closing. "
                 "After = templates spoken with no LLM call; Before = same turns generated by the LLM.")
    lines.append("")
    off, on = summary["off"], summary["on"]
    lines.append("| Per call (avg over 25 scenarios) | Before (lever OFF) | After (lever ON) | Saved |")
    lines.append("|---|---|---|---|")
    lines.append(f"| LLM input tokens | {off['avg_input_tokens']:.1f} | {on['avg_input_tokens']:.1f} | "
                 f"{off['avg_input_tokens']-on['avg_input_tokens']:.1f} |")
    lines.append(f"| LLM output tokens | {off['avg_output_tokens']:.1f} | {on['avg_output_tokens']:.1f} | "
                 f"{off['avg_output_tokens']-on['avg_output_tokens']:.1f} |")
    lines.append(f"| **Total LLM tokens** | **{off['avg_total_tokens']:.1f}** | **{on['avg_total_tokens']:.1f}** | "
                 f"**{saved_tokens:.1f}** |")
    lines.append(f"| LLM calls | {off['avg_llm_calls']:.2f} | {on['avg_llm_calls']:.2f} | {saved_calls:.2f} |")
    lines.append(f"| Template turns | {off['avg_template_turns']:.2f} | {on['avg_template_turns']:.2f} | — |")
    lines.append(f"| LLM cost (USD) | ${off['avg_llm_cost_usd']:.6f} | ${on['avg_llm_cost_usd']:.6f} | ${saved_llm_cost:.6f} |")
    lines.append(f"| ASR cost (USD, illustrative) | ${off['avg_asr_cost_usd']:.6f} | ${on['avg_asr_cost_usd']:.6f} | ${off['avg_asr_cost_usd']-on['avg_asr_cost_usd']:.6f} |")
    lines.append(f"| TTS cost (USD, illustrative) | ${off['avg_tts_cost_usd']:.6f} | ${on['avg_tts_cost_usd']:.6f} | ${off['avg_tts_cost_usd']-on['avg_tts_cost_usd']:.6f} |")
    lines.append(f"| **Total cost per call (USD)** | **${off['avg_total_cost_usd']:.6f}** | **${on['avg_total_cost_usd']:.6f}** | **${saved_cost:.6f}** |")
    lines.append("")
    pct_tok = (saved_tokens / off["avg_total_tokens"] * 100.0) if off["avg_total_tokens"] else 0.0
    pct_cost = (saved_cost / off["avg_total_cost_usd"] * 100.0) if off["avg_total_cost_usd"] else 0.0
    lines.append(f"Headline: the template lever avoids **{saved_tokens:.1f} LLM tokens/call "
                 f"({pct_tok:.1f}% of LLM tokens) and {saved_calls:.2f} LLM calls/call**, "
                 f"a total cost reduction of **{pct_cost:.1f}%** per call under the illustrative price table.")
    lines.append("")
    lines.append("## Savings by template kind (lever OFF run, tokens that the lever avoids)")
    lines.append("")
    lines.append("| Template kind | Turns (over 25 calls) | Input tokens | Output tokens | Total |")
    lines.append("|---|---|---|---|---|")
    for kind in ("greeting", "verification_prompt", "link_confirmation", "closing"):
        k = per_kind.get(kind, {"calls": 0, "input": 0, "output": 0})
        lines.append(f"| {kind} | {k['calls']} | {k['input']} | {k['output']} | {k['input']+k['output']} |")
    tot_in = sum(k["input"] for k in per_kind.values())
    tot_out = sum(k["output"] for k in per_kind.values())
    lines.append(f"| **Total** | {sum(k['calls'] for k in per_kind.values())} | {tot_in} | {tot_out} | {tot_in+tot_out} |")
    lines.append("")
    lines.append("## Limitations")
    lines.append("")
    lines.append("- Token counts are approximate (no BPE tokenizer installed); Arabic and English both use the same estimator.")
    lines.append("- Prices are illustrative placeholders, not vendor quotes; edit `voiceagent/config.py:PriceTable`.")
    lines.append("- ASR/TTS costs use the simulate TTS length model for audio duration (input, not measurement); "
                 "the lever does not change audio seconds — its saving is LLM tokens/calls.")
    lines.append("- Note that verification-fact turns and tool turns still use the LLM for interpretation/drafting; "
                 "the lever only removes the four named template turns.")
    lines.append("- Real-provider billing is NOT TESTED.")
    lines.append("")
    lines.append("## Per-scenario totals (tokens · LLM cost USD)")
    lines.append("")
    lines.append("| Scenario | Before tokens | After tokens | Before LLM $ | After LLM $ |")
    lines.append("|---|---|---|---|---|")
    for i, r in enumerate(runs["off"]):
        a = runs["on"][i]
        lines.append(f"| {r['scenario']} | {r['total_tokens']} | {a['total_tokens']} | "
                     f"{r['llm_cost_usd']:.6f} | {a['llm_cost_usd']:.6f} |")
    text = "\n".join(lines) + "\n"
    (REPORTS_DIR / "cost.md").write_text(text, encoding="utf-8")
    return text
