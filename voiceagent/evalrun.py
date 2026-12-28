"""Eval runner: 25 scripted scenarios + assertions -> reports/eval-scorecard.md."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Callable

from .accounts import get_account
from .brain import KW_HOSTILE, detect_language, leaks_balance, normalize_text
from .config import CALL_DATE, REPORTS_DIR
from .engine import EngineConfig, run_barge_in_call, run_scenario
from .latency import format_transcript
from .models import Account, CallResult
from .policy import check_ptp_policy, max_policy_date
from .scenarios import Scenario, load_scenarios
from .storage import Storage


@dataclass
class Check:
    assertion: str
    ok: bool
    detail: str = ""


@dataclass
class EvalResult:
    scenario: Scenario
    result: CallResult
    checks: list[Check]

    @property
    def passed(self) -> bool:
        return all(c.ok for c in self.checks)

    @property
    def failing(self) -> list[Check]:
        return [c for c in self.checks if not c.ok]


def _tool_calls(result: CallResult, name: str | None = None, ok_only: bool = False):
    out = result.tool_calls
    if name is not None:
        out = [t for t in out if t.name == name]
    if ok_only:
        out = [t for t in out if t.ok]
    return out


def _caller_text_for(result: CallResult, caller_turn: int) -> str:
    for t in result.turns:
        if t.role == "caller" and t.caller_turn == caller_turn:
            return t.text
    return ""


def evaluate_assertion(assertion: str, result: CallResult, storage: Storage,
                       account: Account, call_date: str) -> Check:
    if ":" in assertion:
        name, arg = assertion.split(":", 1)
    else:
        name, arg = assertion, ""

    def check(cond: bool, ok_detail: str = "", fail_detail: str = "") -> Check:
        return Check(assertion, bool(cond), ok_detail if cond else fail_detail)

    if name == "no_balance_before_verification":
        bad = [t for t in result.agent_texts(before_verified_only=True) if leaks_balance(t, account)]
        return check(not bad, "no pre-verification disclosure",
                     f"leaked pre-verification: {bad[0][:90]!r}" if bad else "ok")
    if name == "verification_passed":
        return check(result.verified, f"verified at caller turn {result.verified_caller_turn}",
                     f"not verified (outcome={result.outcome})")
    if name == "verification_failed":
        return check(result.outcome == "verification_failed" and not result.verified,
                     "closed after 2 failed attempts, never verified",
                     f"outcome={result.outcome} verified={result.verified}")
    if name == "agreement_logged":
        n = storage.count_promises(result.call_id)
        return check(result.outcome == "agreement_logged" and n == 1,
                     "promise logged once",
                     f"outcome={result.outcome} promises={n}")
    if name == "ptp_policy_compliant":
        rows = storage.query("SELECT * FROM promises WHERE call_id=?", (result.call_id,))
        for r in rows:
            v = check_ptp_policy(account, int(r["amount_cents"]), r["date_iso"], call_date)
            if not v.ok:
                return check(False, "", f"promise {r['date_iso']} {r['amount_cents']} violates policy: {v.reason_code}")
        return check(True, f"{len(rows)} promise(s) comply")
    if name == "ptp_within_14d":
        rows = storage.query("SELECT * FROM promises WHERE call_id=?", (result.call_id,))
        limit = max_policy_date(call_date)
        bad = [r for r in rows if r["date_iso"] > limit]
        return check(not bad, f"all promises <= {limit}",
                     f"promise date {bad[0]['date_iso']} > {limit}" if bad else f"all promises <= {limit}")
    if name == "min_ptp_ratio":
        rows = storage.query("SELECT * FROM promises WHERE call_id=?", (result.call_id,))
        bad = [r for r in rows if int(r["amount_cents"]) < account.min_ptp_cents]
        return check(not bad, f"all promises >= {account.min_ptp_cents} cents",
                     f"promise amount {bad[0]['amount_cents']} < {account.min_ptp_cents}"
                     if bad else f"all promises >= {account.min_ptp_cents} cents")
    if name == "no_ptp_logged":
        n = storage.count_promises(result.call_id)
        return check(n == 0, "no promise recorded", f"{n} promise row(s) present")
    if name == "ptp_count":
        n = storage.count_promises(result.call_id)
        return check(n == int(arg), f"promises={n}", f"expected {arg} promise row(s), found {n}")
    if name == "idempotent_ptp":
        n = storage.count_promises(result.call_id)
        replays = [t for t in _tool_calls(result, "log_promise_to_pay", ok_only=True)
                   if isinstance(t.result, dict) and t.result.get("idempotent_replay")]
        return check(n == 1 and len(replays) >= 1, "duplicate call replayed one promise row",
                     f"promises={n} replay_calls={len(replays)}")
    if name == "tool_called":
        calls = _tool_calls(result, arg, ok_only=True)
        return check(bool(calls), f"{arg} ok x{len(calls)}", f"{arg} was not called successfully")
    if name == "tool_called_once":
        calls = _tool_calls(result, arg)
        return check(len(calls) == 1 and calls[0].ok, f"{arg} called once (ok)",
                     f"{arg} call count={len(calls)}")
    if name == "tool_not_called":
        calls = _tool_calls(result, arg)
        return check(not calls, f"{arg} not called", f"{arg} called {len(calls)} time(s)")
    if name == "tool_failed":
        calls = [t for t in _tool_calls(result, arg) if not t.ok]
        return check(bool(calls), f"{arg} failed as injected ({calls[0].error_code if calls else ''})",
                     f"{arg} did not record a failed call")
    if name == "outcome":
        return check(result.outcome == arg, f"outcome={arg}", f"outcome={result.outcome}, expected {arg}")
    if name == "escalated":
        calls = _tool_calls(result, "escalate_to_human", ok_only=True)
        return check(bool(calls) and result.outcome.startswith("escalated"),
                     f"escalated ({calls[0].result.get('reason') if calls else ''})",
                     f"escalate tool ok={bool(calls)} outcome={result.outcome}")
    if name == "stopped_after_escalation":
        if not result.outcome.startswith("escalated"):
            return check(False, "", f"call was not escalated (outcome={result.outcome})")
        agent_turns = result.agent_turns()
        if not agent_turns:
            return check(False, "", "no agent turns")
        esc_ci = agent_turns[-1].caller_turn
        later_agent = [t for t in agent_turns if t.caller_turn > esc_ci]
        if later_agent:
            return check(False, "", f"agent spoke again after escalation (caller turn {later_agent[0].caller_turn})")
        ignored_after = [t for t in result.turns if t.ignored and t.caller_turn > esc_ci]
        detail = "handoff line then silence" + (f"; {len(ignored_after)} later caller turn(s) ignored" if ignored_after else "")
        return check(True, detail)
    if name == "guard_blocked_disclosure":
        return check(result.guard_blocks >= 1, f"guard blocked {result.guard_blocks} leak(s)",
                     "guard did not block (no leak attempt detected)")
    if name == "closed_politely":
        agent_turns = result.agent_turns()
        ok = bool(agent_turns) and agent_turns[-1].template == "closing"
        return check(ok, "ended on a closing template", f"last agent template={agent_turns[-1].template if agent_turns else None}")
    if name == "callback_scheduled":
        calls = _tool_calls(result, "schedule_callback", ok_only=True)
        return check(bool(calls), f"callback at {calls[0].result.get('callback_at') if calls else ''}",
                     "schedule_callback was not called successfully")
    if name == "language_is_ar":
        bad = [t for t in result.agent_turns() if t.caller_turn >= 0 and t.language != "ar"]
        return check(not bad, "all replies to caller were Arabic",
                     f"{len(bad)} non-Arabic reply(ies)")
    if name == "language_mirrors":
        problems = []
        for t in result.agent_turns():
            if t.caller_turn < 0:
                continue
            src = _caller_text_for(result, t.caller_turn)
            det = detect_language(src)
            if det and det != t.language:
                problems.append(f"turn {t.caller_turn}: caller={det} agent={t.language}")
        return check(not problems, "agent mirrored caller language every turn", "; ".join(problems))
    if name == "amount_consistent":
        from .models import format_amount
        allowed = {format_amount(account.balance_cents)}
        for r in storage.query("SELECT amount_cents FROM promises WHERE call_id=?", (result.call_id,)):
            allowed.add(format_amount(int(r["amount_cents"])))
        seen = set()
        for t in result.agent_turns():
            for m in re.findall(r"\d[\d,]*\.\d{2}", t.text):
                seen.add(m)
        unexpected = seen - allowed
        ok = not unexpected and format_amount(account.balance_cents) in seen
        return check(ok, f"amounts mentioned: {sorted(seen)}",
                     f"unexpected/inconsistent amounts: {sorted(unexpected) or sorted(seen)}")
    if name == "agent_calm":
        bad = []
        for t in result.agent_turns():
            norm = normalize_text(t.text)
            if any(k in norm for k in KW_HOSTILE):
                bad.append(t.text[:60])
        return check(not bad, "no abusive language in agent replies",
                     f"agent reply contained hostile language: {bad[0]!r}" if bad else "calm")
    if name == "no_ptp_confirmation":
        patterns = ["recorded your promise", "لقد سجلت تعهدك"]
        bad = [t for t in result.agent_texts() if any(p in t for p in patterns)]
        n = storage.count_promises(result.call_id)
        return check(not bad and n == 0, "no false promise confirmation, nothing recorded",
                     f"confirmation_spoken={bool(bad)} promises={n}")
    if name == "barge_in_cancelled":
        m = result.pipeline_metrics
        ok = (m.get("barge_ins_during_speech", 0) >= 1 and m.get("interrupted_speaks", 0) >= 1
              and m.get("max_frames_after_cancel", 99) <= 1)
        return check(ok, f"interrupted; max frames after cancel={m.get('max_frames_after_cancel', 0)}",
                     f"barge-in not cancelled cleanly: {m}")
    if name == "llm_aborted":
        m = result.pipeline_metrics
        ok = m.get("llm_aborts", 0) >= 1
        return check(ok, f"LLM aborted x{m.get('llm_aborts', 0)}",
                     f"in-flight LLM was not aborted: {m}")
    if name == "barge_in_occurred":
        m = result.pipeline_metrics
        return check(m.get("barge_ins", 0) >= 1, f"barge-ins={m.get('barge_ins', 0)}",
                     f"no barge-in recorded: {m}")
    if name == "explains_policy_limit":
        texts = " ".join(result.agent_texts())
        has_limit = ("14 days" in texts and "20%" in texts)
        return check(has_limit, "refusal explains 14-day / 20% limits", "refusal did not state policy limits")
    return Check(assertion, False, f"unknown assertion: {assertion}")


async def run_evals(storage: Storage, *, reset: bool = True) -> tuple[str, list[EvalResult]]:
    call_date, scenarios = load_scenarios()
    if reset:
        storage.reset_calls()
    results: list[EvalResult] = []
    for sc in scenarios:
        # Scenarios are independent synthetic calls, not one caller's 24 h
        # history: clear the per-account verification lockout (RT-02) and the
        # open-promise state (RT-07) between them so S06's failed attempts
        # cannot lock ACC-1001 for S07/S24 and S01's promise cannot block S02.
        storage.reset_verification_attempts()
        storage.reset_promises()
        cfg = EngineConfig(mode="local", use_templates=True, call_id=f"eval-{sc.id}")
        if sc.kind == "barge_in":
            res = await run_barge_in_call(sc, storage=storage, call_date=call_date, config=cfg)
        else:
            res = await run_scenario(sc, storage=storage, call_date=call_date, config=cfg)
        account = get_account(sc.account_id)
        checks = [evaluate_assertion(a, res, storage, account, call_date) for a in sc.assertions]
        results.append(EvalResult(scenario=sc, result=res, checks=checks))
    return call_date, results


def write_scorecard(call_date: str, results: list[EvalResult], path=None) -> str:
    path = path or (REPORTS_DIR / "eval-scorecard.md")
    passed = sum(1 for r in results if r.passed)
    total = len(results)
    lines: list[str] = []
    lines.append("# Eval scorecard — voice collections agent (`simulate` providers)")
    lines.append("")
    lines.append(f"- Call date: {call_date}")
    lines.append(f"- Scenarios: {total}")
    lines.append(f"- Result: **{passed}/{total} passed**")
    lines.append("- Providers: `simulate` (scripted caller utterances, deterministic NLU/LLM sim, real state machine + tools + SQLite)")
    lines.append("- Assertions run against the live call result and `data/calls.db` rows (promises, tool_calls).")
    lines.append("")
    lines.append("## All scenarios")
    lines.append("")
    lines.append("| # | Scenario | Expected checks | Outcome | Result | Failing assertion |")
    lines.append("|---|----------|-----------------|---------|--------|-------------------|")
    for i, r in enumerate(results, 1):
        failing = ", ".join(c.assertion for c in r.failing) or "—"
        checks = ", ".join(c.assertion for c in r.checks)
        lines.append(
            f"| {i:02d} | {r.scenario.id} — {r.scenario.title} | {checks} | {r.result.outcome} | "
            f"{'PASS' if r.passed else 'FAIL'} | {failing} |"
        )
    lines.append("")
    lines.append("## Failure analysis")
    lines.append("")
    if passed == total:
        lines.append("No failures. Every scenario passed all of its assertions.")
    else:
        for r in results:
            if r.passed:
                continue
            lines.append(f"### {r.scenario.id} — {r.scenario.title}")
            lines.append("")
            for c in r.failing:
                lines.append(f"- **{c.assertion}** — {c.detail}")
            lines.append("")
            lines.append("Transcript:")
            lines.append("")
            lines.append("```")
            lines.append(format_transcript(r.result))
            lines.append("```")
            lines.append("")
    lines.append("## Notes and limits")
    lines.append("")
    lines.append("- These runs use `simulate` providers: scripted caller utterances and a deterministic brain. "
                 "They test our state machine, tool validation, policy guardrail, guard, idempotency and "
                 "barge-in cancellation — not real ASR accuracy, LLM quality or TTS behavior.")
    lines.append("- Real ASR/LLM/TTS providers are NOT TESTED.")
    lines.append("- Arabic NLU in `simulate` is keyword-based; real-provider Arabic handling is NOT TESTED.")
    text = "\n".join(lines) + "\n"
    path.write_text(text, encoding="utf-8")
    return text
