"""Repo self-audit: cross-check code, evals, generated reports and docs.

Run after the verification chain (pytest, eval, bench --n 50, cost, call, smoke):

    python scripts/cross_check.py

Checks are static/file-level and fast; exits non-zero if anything is inconsistent.
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

FAILS: list[str] = []
PASSES: list[str] = []


def check(cond: bool, label: str, detail: str = "") -> None:
    if cond:
        PASSES.append(label)
    else:
        FAILS.append(f"{label} — {detail}")
        print(f"FAIL: {label} — {detail}")


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ---------------------------------------------------------------- scenarios
raw = yaml.safe_load(read("evals/scenarios.yaml"))
scenarios = raw["scenarios"]
ids = [s["id"] for s in scenarios]
check(len(scenarios) == 25, "25 scenarios in evals/scenarios.yaml", f"found {len(scenarios)}")
check(len(set(ids)) == 25, "scenario ids unique", f"{len(set(ids))} unique")

evalrun_src = read("voiceagent/evalrun.py")
implemented = set(re.findall(r'if name == "([a-z0-9_]+)"', evalrun_src))
used = {a.split(":")[0] for s in scenarios for a in s["assertions"]}
check(used <= implemented, "all scenario assertions implemented in evalrun.py",
      f"missing: {sorted(used - implemented)}")
check(all(s.get("assertions") for s in scenarios), "every scenario has assertions")
check(all(s.get("account_id", "").startswith("ACC-") for s in scenarios), "every scenario names a mock account")

tags = {t for s in scenarios for t in s.get("tags", [])}
required_tags = {
    "happy_path", "verification_fail", "verification_gate", "ptp_in_policy", "ptp_out_of_policy",
    "silence", "wrong_number", "barge_in", "noisy_line", "dispute", "hostile", "arabic",
    "code_switch", "repeated_question", "tool_failure", "idempotency", "escalation",
}
check(required_tags <= tags, "brief's scenario categories are tagged in the YAML",
      f"missing: {sorted(required_tags - tags)}")
kinds = {s.get("kind", "dialogue") for s in scenarios}
check({"dialogue", "barge_in"} <= kinds, "barge-in scenarios use kind: barge_in")

# ---------------------------------------------------------------- code shape
from voiceagent.messages import TEMPLATE_KINDS  # noqa: E402
from voiceagent.tools import TOOL_SCHEMAS  # noqa: E402
from voiceagent.agent import CallState  # noqa: E402
from voiceagent.config import PriceTable, LatencyConfig  # noqa: E402

check(set(TOOL_SCHEMAS) == {"send_payment_link", "schedule_callback", "escalate_to_human", "log_promise_to_pay"},
      "exactly the 4 briefed tools exist", str(sorted(TOOL_SCHEMAS)))
check(all(s["parameters"].get("additionalProperties") is False and s["parameters"].get("required")
          for s in TOOL_SCHEMAS.values()), "all tool schemas validated (required + no extra props)")
check(set(TEMPLATE_KINDS) == {"greeting", "verification_prompt", "link_confirmation", "closing"},
      "4 template kinds match the brief", str(TEMPLATE_KINDS))
check([s.value for s in CallState] == ["opening", "verifying", "negotiating", "escalated", "closed"],
      "state machine has opening/verifying/negotiating/escalated/closed")
check(LatencyConfig().asr_ms == 90.0 and LatencyConfig().llm_first_token_ms == 180.0
      and LatencyConfig().tts_first_audio_ms == 80.0, "configured latency defaults are 90/180/80 ms")
check("ILLUSTRATIVE" in PriceTable().label.upper(), "price table is marked ILLUSTRATIVE")

# ---------------------------------------------------------------- reports exist
for rel in ["reports/eval-scorecard.md", "reports/latency.md", "reports/cost.md",
            "reports/demo-S01_happy_path.md"]:
    check((ROOT / rel).exists() and (ROOT / rel).stat().st_size > 200, f"report exists: {rel}")

scorecard = read("reports/eval-scorecard.md")
check("**25/25 passed**" in scorecard or "**25/25" in scorecard, "scorecard reports 25/25 passed",
      "scorecard summary line missing")
missing_ids = [i for i in ids if f"| {i} " not in scorecard and f"{i} —" not in scorecard]
check(not missing_ids, "all 25 scenarios appear in eval-scorecard.md", f"missing: {missing_ids}")
check("| 25 |" in scorecard, "scorecard table has all 25 rows")

lat_dir = ROOT / "reports" / "latency"
for mode in ("configured", "local"):
    call_files = sorted((lat_dir / mode).glob("call-*.json"))
    check(len(call_files) == 50, f"{mode}: 50 per-call JSON files", f"found {len(call_files)}")
    check((lat_dir / mode / "summary.json").exists(), f"{mode}: summary.json exists")
    # every per-call JSON is internally consistent: ttfb == asr + llm + tts
    bad = 0
    for f in call_files:
        obj = json.loads(f.read_text())
        for t in obj["turns"]:
            if abs(t["ttfb_ms"] - (t["asr_ms"] + t["llm_ms"] + t["tts_ms"])) > 0.02:
                bad += 1
    check(bad == 0, f"{mode}: ttfb == asr + llm + tts in every turn row", f"{bad} bad rows")

# ---------------------------------------------------------------- docs <-> reports
lat_md = read("reports/latency.md")
readme = read("README.md")


def _mode_block(mode: str) -> str:
    m = re.search(rf"## `{mode}` mode(.*?)(?=\n## |\Z)", lat_md, re.S)
    return m.group(1) if m else ""


def _row(block: str, label_part: str) -> list[str]:
    for line in block.splitlines():
        if line.startswith("|") and label_part in line:
            cells = [c.strip().replace("*", "") for c in line.strip("|").split("|")]
            return cells
    return []


lat_vals: dict[str, dict[str, str]] = {}
for mode in ("configured", "local"):
    blk = _mode_block(mode)
    rows = {
        "asr": _row(blk, "ASR hop"),
        "llm": _row(blk, "LLM TTFT hop"),
        "tts": _row(blk, "TTS TTFB hop"),
        "all": _row(blk, "TTFB total** (vad_end"),
        "llm_turns": _row(blk, "TTFB total, LLM turns only"),
        "tpl_turns": _row(blk, "TTFB total, template turns only"),
    }
    for k, cells in rows.items():
        if not cells:
            check(False, f"latency.md {mode} row '{k}' found")
            continue
        lat_vals[f"{mode}.{k}"] = {"p50": cells[2], "p95": cells[3]}

# README table must quote the p50/p95 from the current report
for key, vals in lat_vals.items():
    check(vals["p50"] in readme and vals["p95"] in readme,
          f"README table matches latency.md p50/p95 for {key}",
          f"p50={vals['p50']} p95={vals['p95']} not both in README")

cfg_llm_p50 = lat_vals.get("configured.llm_turns", {}).get("p50", "")
cfg_tpl_p50 = lat_vals.get("configured.tpl_turns", {}).get("p50", "")
loc_p50 = lat_vals.get("local.all", {}).get("p50", "")
for doc in ["docs/adr/ADR-001-single-agent-and-tools.md", "docs/demo-script.md"]:
    s = read(doc)
    check(cfg_llm_p50 != "" and cfg_llm_p50 in s, f"{doc} quotes current configured LLM-turn p50", cfg_llm_p50)
s_adr3 = read("docs/adr/ADR-003-template-short-circuit.md")
check(cfg_tpl_p50 in s_adr3 and cfg_llm_p50 in s_adr3,
      "ADR-003 quotes current template/LLM p50s", f"{cfg_tpl_p50} / {cfg_llm_p50}")
check(loc_p50 in read("docs/demo-script.md"), "demo-script quotes current local p50", loc_p50)

cost_md = read("reports/cost.md")
for needle in ["ILLUSTRATIVE", "Before (lever OFF)", "After (lever ON)"]:
    check(needle in cost_md, f"cost.md contains '{needle}'")
# extract before/after total tokens and saved from cost.md into README consistency
m = re.search(r"\|\s*\*\*Total LLM tokens\*\*\s*\|\s*\*\*([\d,.]+)\*\*\s*\|\s*\*\*([\d,.]+)\*\*\s*\|\s*\*\*([\d,.]+)\*\*", cost_md)
check(m is not None, "cost.md headline row parsed")
if m:
    before, after, saved = m.groups()
    readme_flat = readme.replace(",", "")
    for v in (before, after, saved):
        check(v.replace(",", "") in readme_flat, f"README cost table matches cost.md value {v}", v)
    pct = re.search(r"\(([\d.]+)% of LLM tokens\)", cost_md)
    check(pct is not None and pct.group(1) in readme, "README quotes cost.md % saving",
          pct.group(1) if pct else "no % in cost.md")
    per_kind_total = re.search(r"\*\*Total\*\*\s*\|\s*\d+\s*\|\s*\d+\s*\|\s*\d+\s*\|\s*([\d]+)", cost_md)
    check(per_kind_total is not None and f"{int(per_kind_total.group(1)):,}" in readme,
          "README quotes per-kind total tokens", per_kind_total.group(1) if per_kind_total else "")

# ---------------------------------------------------------------- docs <-> sqlite
db = ROOT / "data" / "calls.db"
check(db.exists(), "data/calls.db exists after verification chain")
if db.exists():
    con = sqlite3.connect(str(db))
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    expected = {"calls", "turns", "waterfalls", "tool_calls", "promises", "payment_links",
                "callbacks", "escalations", "events", "verification_attempts",
                "wrong_number_claims"}
    check(expected <= tables, "SQLite has all expected tables", f"missing: {sorted(expected - tables)}")
    measurement = read("docs/measurement.md")
    for t in expected:
        check(f"`{t}`" in measurement, f"docs/measurement.md documents table {t}")
    cols = {r[1] for r in con.execute("PRAGMA table_info(calls)")}
    for c in ["call_id", "scenario", "mode", "outcome", "verified", "llm_input_tokens",
              "llm_output_tokens", "llm_calls", "template_turns", "duration_s"]:
        check(c in cols, f"calls table has column {c}")
    prom_pk = [r[1] for r in con.execute("PRAGMA table_info(promises)") if r[5] == 1]
    check(prom_pk == ["call_id"], "promises PK is call_id (idempotent per call)", str(prom_pk))
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in expected}
    check(counts["calls"] >= 25, "calls table populated", str(counts["calls"]))
    check(counts["waterfalls"] >= 200, "waterfalls table populated", str(counts["waterfalls"]))
    check(counts["tool_calls"] > 0 and counts["promises"] > 0, "tool_calls and promises populated",
          f"tool_calls={counts['tool_calls']} promises={counts['promises']}")
    con.close()

# ---------------------------------------------------------------- docs file refs
ref_re = re.compile(r"`((?:reports|docs|evals|tests|scripts|voiceagent)/[A-Za-z0-9_./\-]+)`")
missing_refs = set()
for rel in ["README.md", "docs/measurement.md", "docs/demo-script.md",
            "docs/adr/ADR-001-single-agent-and-tools.md", "docs/adr/ADR-002-streaming-and-barge-in.md",
            "docs/adr/ADR-003-template-short-circuit.md"]:
    for m in ref_re.finditer(read(rel)):
        token = m.group(1).split(":")[0].rstrip(".")
        if "<" in token or "XX" in token or "*" in token or token.endswith("/"):
            continue
        if not (ROOT / token).exists():
            missing_refs.add((rel, token))
check(not missing_refs, "every file path referenced in docs exists", str(sorted(missing_refs)[:5]))

# README required sections / content
for phrase in ["Problem statement", "Three run commands", "Architecture", "Latency",
               "Eval", "Cost", "NOT TESTED", "Compliance", "recording consent", "PII",
               "qualified legal review", "350 ms TTFB"]:
    check(phrase.lower() in readme.lower(), f"README covers '{phrase}'")

# ---------------------------------------------------------------- CLI + providers
import subprocess  # noqa: E402

r = subprocess.run([sys.executable, "-m", "voiceagent", "--help"], cwd=ROOT,
                   capture_output=True, text=True)
check(r.returncode == 0, "`python -m voiceagent --help` works", r.stderr[-200:])
for sub in ("eval", "bench", "call", "cost", "serve"):
    check(sub in r.stdout, f"CLI subcommand '{sub}' present")
r2 = subprocess.run([sys.executable, "-m", "voiceagent", "call", "--scenario", "NOPE"], cwd=ROOT,
                    capture_output=True, text=True)
check(r2.returncode == 2, "unknown scenario exits cleanly with code 2", f"rc={r2.returncode}")

import os  # noqa: E402
from voiceagent.providers import (  # noqa: E402
    ProviderNotConfigured, make_asr_provider, make_llm_provider, make_tts_provider,
)
_clean_env = {k: v for k, v in os.environ.items() if k not in
              {"DEEPGRAM_API_KEY", "OPENAI_API_KEY", "ELEVENLABS_API_KEY", "CARTESIA_API_KEY"}}
_saved = dict(os.environ)
os.environ.clear()
os.environ.update(_clean_env)
try:
    for fn, name in ((make_asr_provider, "deepgram"), (make_llm_provider, "openai"),
                     (make_tts_provider, "elevenlabs"), (make_tts_provider, "cartesia")):
        try:
            fn(name=name)
            check(False, f"{name} adapter without key raises ProviderNotConfigured")
        except ProviderNotConfigured:
            check(True, f"{name} adapter without key raises ProviderNotConfigured")
finally:
    os.environ.clear()
    os.environ.update(_saved)

# no secrets / no tracked db
r3 = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True)
tracked = r3.stdout.splitlines()
check(not any(t.startswith("data/") for t in tracked), "no data/*.db tracked in git")
blob = "\n".join((ROOT / t).read_text(errors="ignore") for t in tracked
                 if (ROOT / t).exists() and not t.endswith((".db", ".md"))
                 and t != "scripts/cross_check.py")
check(re.search(r"sk-[A-Za-z0-9]{16,}", blob) is None
      and re.search(r"Bearer\s+(?!\{)[A-Za-z0-9._-]{20,}", blob) is None
      and "BEGIN PRIVATE KEY" not in blob,
      "no obvious secret strings in source")

print(f"\n{len(PASSES)} checks passed, {len(FAILS)} failed")
if FAILS:
    print("\nFAILURES:")
    for f in FAILS:
        print(" -", f)
    sys.exit(1)
print("CROSS-CHECK OK")
