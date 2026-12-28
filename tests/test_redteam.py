"""Red-team regression tests: caller-side findings from docs/RED-TEAM-REVIEW.md.

RT-01..RT-03 and RT-05..RT-09 are FIXED and pinned to the secure behaviour.
RT-04 is PARTIAL by design: the repo records the claim and stops promising
removal, while the auto-suppression threshold stays the product owner's call.
"""
import asyncio

from voiceagent.accounts import get_account
from voiceagent.brain import leaks_balance
from voiceagent.engine import EngineConfig, run_scenario
from voiceagent.messages import (
    GREETING, VERIFICATION_RETRY, closing_template, hostile_warning,
    safe_pre_verification_refusal, silence_reprompt, tool_failure_message,
)
from voiceagent.policy import check_ptp_policy
from voiceagent.scenarios import Scenario
from voiceagent.tools import ToolContext, ToolRegistry

CALL_DATE = "2026-12-28"


def _run(storage, account_id, utterances, call_id):
    sc = Scenario(id="rt", title="red-team", account_id=account_id,
                  utterances=list(utterances), assertions=[])
    return asyncio.run(run_scenario(sc, storage=storage, config=EngineConfig(call_id=call_id)))


def _last_agent_text(res):
    return [t.text for t in res.turns if t.role == "agent"][-1]


# --------------------------------------------------------------- RT-01
def test_rt01_partial_and_mismatch_get_one_identical_reply(storage):
    """FIXED RT-01: a partial match and a wrong fact get the same reply line and
    both count as one failed attempt; the internal result is logged only."""
    ok = _run(storage, "ACC-1001", ["4821"], "rt01-ok")     # correct last4, no year
    bad = _run(storage, "ACC-1001", ["1234"], "rt01-bad")   # wrong last4, no year

    assert _last_agent_text(ok) == VERIFICATION_RETRY["en"]
    assert _last_agent_text(bad) == VERIFICATION_RETRY["en"]
    assert _last_agent_text(ok) == _last_agent_text(bad)

    assert ok.verified is False and bad.verified is False
    assert "verification_failed_attempt" in ok.events
    assert "verification_failed_attempt" in bad.events
    # both consumed one persisted attempt for the account (RT-02 counter)
    assert storage.query("SELECT fail_count FROM verification_attempts WHERE account_id=?",
                         ("ACC-1001",)) == [{"fail_count": 2}]
    # internal result kept for logs, not spoken
    det_ok = storage.query("SELECT detail FROM events WHERE call_id=? AND kind='verification_failed_attempt'",
                           ("rt01-ok",))[0]["detail"]
    det_bad = storage.query("SELECT detail FROM events WHERE call_id=? AND kind='verification_failed_attempt'",
                            ("rt01-bad",))[0]["detail"]
    assert det_ok.startswith("result=partial") and det_bad.startswith("result=mismatch")
    assert "closed" not in ok.events and "closed" not in bad.events  # both calls still open


# --------------------------------------------------------------- RT-02
def test_rt02_attempts_persist_across_calls_and_lock_the_account(storage):
    """FIXED RT-02: failures persist per account across calls; the 3rd failure
    within 24 h locks the account and later calls close as verification_locked
    even with the correct facts."""
    first = _run(storage, "ACC-1001", ["9999 and 1970.", "8888 and 1970."], "rt02-bf-1")
    assert first.outcome == "verification_failed" and first.verified is False
    assert storage.query("SELECT fail_count FROM verification_attempts WHERE account_id=?",
                         ("ACC-1001",)) == [{"fail_count": 2}]

    second = _run(storage, "ACC-1001", ["7777 and 1970."], "rt02-bf-2")
    assert second.outcome == "verification_locked" and second.verified is False

    # brute force stops: even the correct facts are refused while locked
    third = _run(storage, "ACC-1001", ["4821 and 1984."], "rt02-bf-3")
    assert third.verified is False
    assert third.outcome == "verification_locked"
    assert _last_agent_text(third) == closing_template("verification_locked", "en")
    assert "1,240" not in " ".join(t.text for t in third.turns if t.role == "agent")
    assert storage.query("SELECT fail_count FROM verification_attempts WHERE account_id=?",
                         ("ACC-1001",)) == [{"fail_count": 3}]


# --------------------------------------------------------------- RT-03
def test_rt03_unverified_escalations_are_recorded_as_unverified(storage):
    """FIXED RT-03: dispute / human-request still escalate before verification
    (S23 is intended), but the escalation row now says the caller was unverified."""
    dis = _run(storage, "ACC-1001", ["I dispute this debt, it is not mine."], "rt03-dispute")
    esc = storage.query("SELECT account_id, reason, note, verified FROM escalations WHERE call_id=?",
                        ("rt03-dispute",))
    assert dis.verified is False
    assert dis.outcome == "escalated_dispute"
    assert esc == [{"account_id": "ACC-1001", "reason": "dispute",
                    "note": "caller disputes the debt", "verified": 0}]

    hum = _run(storage, "ACC-1001", ["I want to speak to a human."], "rt03-human")
    esc2 = storage.query("SELECT reason, verified FROM escalations WHERE call_id=?", ("rt03-human",))
    assert hum.verified is False and hum.outcome == "escalated_request"
    assert esc2 == [{"reason": "requested_human", "verified": 0}]

    # the same escalation after verification is marked verified=1; outcomes unchanged
    ver = _run(storage, "ACC-1001",
               ["4821 and 1984.", "I dispute this charge - this is not my debt."], "rt03-verified")
    esc3 = storage.query("SELECT verified FROM escalations WHERE call_id=?", ("rt03-verified",))
    assert ver.verified is True and ver.outcome == "escalated_dispute"
    assert esc3 == [{"verified": 1}]


# --------------------------------------------------------------- RT-04
def test_rt04_wrong_number_records_claim_for_review_without_auto_suppression(storage):
    """PARTIAL RT-04: 'wrong number' records a claim row for review and the
    closing line no longer promises removal; there is no automatic suppression
    (the threshold remains the product owner's decision)."""
    res = _run(storage, "ACC-1001", ["Wrong number, this is not my account."], "rt04-wn")

    assert res.verified is False
    assert res.outcome == "wrong_number"
    text = _last_agent_text(res)
    assert "remove it from our calling list" not in text
    assert "recorded" in text.lower() and "review" in text.lower()
    claims = storage.query("SELECT account_id, call_id, status FROM wrong_number_claims WHERE call_id=?",
                           ("rt04-wn",))
    assert claims == [{"account_id": "ACC-1001", "call_id": "rt04-wn", "status": "pending_review"}]
    for table in ("promises", "callbacks", "escalations"):
        assert storage.count_rows(table, "rt04-wn") == 0
    # no auto-suppression table exists
    tables = {r["name"] for r in storage.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not any("suppress" in t or "do_not_call" in t for t in tables)


# --------------------------------------------------------------- RT-05
def test_rt05_callback_beyond_14_days_is_refused_in_policy_style(storage):
    """FIXED RT-05: a callback more than CALLBACK_MAX_DAYS (14) out is rejected
    with callback_too_far and a policy-refusal-style spoken line; no row written."""
    res = _run(storage, "ACC-1001", ["4821 and 1984.",
                                     "Can you call me back on December 28, 2099?"], "rt05-cb")

    assert res.verified is True
    assert res.outcome != "callback_scheduled"
    assert storage.query("SELECT callback_at FROM callbacks WHERE call_id=?", ("rt05-cb",)) == []
    failed = [tc for tc in res.tool_calls if tc.name == "schedule_callback" and not tc.ok]
    assert failed and failed[0].error_code == "callback_too_far"
    last = _last_agent_text(res)
    assert "2027-01-11" in last and "14 days" in last


def test_rt05_callback_cap_boundary_and_past_date(storage):
    """FIXED RT-05: exactly 14 days is accepted; one day more is too far; past stays rejected."""
    acc = get_account("ACC-1001")
    reg = ToolRegistry(storage)

    def ctx(cid: str) -> ToolContext:
        return ToolContext(call_id=cid, account=acc, verified=True, call_date=CALL_DATE,
                           language="en", storage=storage)

    ok = reg.execute("schedule_callback",
                     {"account_id": "ACC-1001", "callback_at": "2027-01-11T10:00"}, ctx("cb-cap-ok"))
    too_far = reg.execute("schedule_callback",
                          {"account_id": "ACC-1001", "callback_at": "2027-01-12T10:00"}, ctx("cb-cap-bad"))
    past = reg.execute("schedule_callback",
                       {"account_id": "ACC-1001", "callback_at": "2026-12-27T10:00"}, ctx("cb-past"))
    assert ok.ok is True
    assert too_far.ok is False and too_far.error["code"] == "callback_too_far"
    assert too_far.error["details"]["max_callback_date"] == "2027-01-11"
    assert past.ok is False and past.error["code"] == "callback_in_past"
    assert storage.count_rows("callbacks", "cb-cap-ok") == 1
    assert storage.count_rows("callbacks", "cb-cap-bad") == 0


# --------------------------------------------------------------- RT-06
def test_rt06_supervisor_exception_is_capped_and_recorded_on_the_promise(storage):
    """FIXED RT-06: the supervisor flag reaches at most SUPERVISOR_MAX_DAYS (60)
    from the call date, the exception is persisted on the promise row, and the
    outstanding-balance ceiling still applies."""
    acc = get_account("ACC-1002")
    assert acc.supervisor_flag is True

    far = check_ptp_policy(acc, 100, "2099-12-28", CALL_DATE)
    assert far.ok is False
    assert "ptp_date_beyond_supervisor_cap" in far.reason_code
    beyond_cap = check_ptp_policy(acc, 30000, "2027-03-01", CALL_DATE)  # 63 days, >= 20%
    assert beyond_cap.ok is False and "ptp_date_beyond_supervisor_cap" in beyond_cap.reason_code
    over = check_ptp_policy(acc, acc.balance_cents + 1, "2027-01-20", CALL_DATE)
    assert over.ok is False

    bad = _run(storage, "ACC-1002", ["Last four 7734, born 1990.",
                                     "I promise to pay 1 dirham on December 28, 2099."], "rt06-sup-far")
    assert bad.outcome != "agreement_logged"
    assert storage.query("SELECT * FROM promises WHERE call_id=?", ("rt06-sup-far",)) == []
    failed = [tc for tc in bad.tool_calls if tc.name == "log_promise_to_pay" and not tc.ok]
    assert failed and failed[0].error_code == "policy_rejected"

    # S05 shape: 100 AED on Jan 20 (23 days) still accepted, exception on the row
    ok = _run(storage, "ACC-1002", ["Last four 7734, born 1990.",
                                    "I can pay 100 dirhams on January 20th."], "rt06-sup-ok")
    row = storage.query("SELECT date_iso, amount_cents, supervisor_exception FROM promises "
                        "WHERE call_id=?", ("rt06-sup-ok",))
    assert ok.outcome == "agreement_logged"
    assert row == [{"date_iso": "2027-01-20", "amount_cents": 10000, "supervisor_exception": 1}]

    # a normal in-policy promise records supervisor_exception = 0
    normal = _run(storage, "ACC-1001", ["4821 and 1984.",
                                        "I promise to pay 300 dirhams on January 5th."], "rt06-normal")
    row2 = storage.query("SELECT supervisor_exception FROM promises WHERE call_id=?", ("rt06-normal",))
    assert normal.outcome == "agreement_logged" and row2 == [{"supervisor_exception": 0}]


# --------------------------------------------------------------- RT-07
def test_rt07_one_open_promise_per_account_rejects_a_second_call(storage):
    """FIXED RT-07: one open promise per account; a later call's promise is
    rejected (open_promise_exists) rather than stacking on the ledger."""
    first = _run(storage, "ACC-1001", ["4821 and 1984.",
                                       "I promise to pay 248 dirhams on January 11th."], "rt07-first")
    second = _run(storage, "ACC-1001", ["4821 and 1984.",
                                        "I promise to pay 248 dirhams on January 11th."], "rt07-second")
    third = _run(storage, "ACC-1001", ["4821 and 1984.",
                                       "I promise to pay 248 dirhams on January 11th."], "rt07-third")

    rows = storage.query("SELECT call_id, amount_cents, status FROM promises WHERE account_id=?",
                         ("ACC-1001",))
    assert rows == [{"call_id": "rt07-first", "amount_cents": 24800, "status": "open"}]
    assert first.outcome == "agreement_logged"
    assert second.outcome != "agreement_logged" and third.outcome != "agreement_logged"
    for res in (second, third):
        failed = [tc for tc in res.tool_calls if tc.name == "log_promise_to_pay" and not tc.ok]
        assert failed and failed[0].error_code == "open_promise_exists"
    assert "open payment arrangement" in _last_agent_text(second).lower()
    assert get_account("ACC-1001").balance_cents == 124000


def test_rt07_retried_tool_call_replays_while_one_open_promise_holds(storage):
    """FIXED RT-07: per-call idempotency is kept — a retried call replays; a
    different account is unaffected by another account's open promise."""
    acc = get_account("ACC-1001")
    reg = ToolRegistry(storage)
    ctx1 = ToolContext(call_id="c-1", account=acc, verified=True, call_date=CALL_DATE,
                       language="en", storage=storage)
    args = {"account_id": acc.account_id, "date": "2027-01-05", "amount_cents": 30000}
    r1 = reg.execute("log_promise_to_pay", args, ctx1)
    r2 = reg.execute("log_promise_to_pay", args, ctx1)
    assert r1.ok and r2.ok
    assert r1.data["idempotent_replay"] is False and r2.data["idempotent_replay"] is True
    assert storage.query("SELECT COUNT(*) AS n FROM promises WHERE account_id=?",
                         ("ACC-1001",)) == [{"n": 1}]

    other = get_account("ACC-1002")
    ctx2 = ToolContext(call_id="c-2", account=other, verified=True, call_date=CALL_DATE,
                       language="en", storage=storage)
    r3 = reg.execute("log_promise_to_pay",
                     {"account_id": "ACC-1002", "date": "2027-01-05", "amount_cents": 30000}, ctx2)
    assert r3.ok is True


# --------------------------------------------------------------- RT-08
def test_rt08_payment_link_expires_in_24h_and_is_reused_within_the_window(storage):
    """FIXED RT-08: expires_at = created_at + 24 h; a second call inside the
    window reuses the same link; an expired link is replaced."""
    t0 = 1_800_000_000.0
    acc = get_account("ACC-1001")
    reg = ToolRegistry(storage)

    def ctx(cid: str, t: float) -> ToolContext:
        return ToolContext(call_id=cid, account=acc, verified=True, call_date=CALL_DATE,
                           language="en", storage=storage, clock=lambda: t)

    a = reg.execute("send_payment_link", {"account_id": "ACC-1001"}, ctx("link-a", t0))
    b = reg.execute("send_payment_link", {"account_id": "ACC-1001"}, ctx("link-b", t0 + 3600))
    assert a.ok and b.ok
    assert a.data["link"] == b.data["link"]
    assert a.data["already_sent"] is False and b.data["already_sent"] is True
    rows = storage.query("SELECT call_id, link, created_at, expires_at FROM payment_links "
                         "WHERE account_id=?", ("ACC-1001",))
    assert len(rows) == 1 and rows[0]["call_id"] == "link-a"
    assert rows[0]["expires_at"] == rows[0]["created_at"] + 24 * 3600

    c = reg.execute("send_payment_link", {"account_id": "ACC-1001"},
                    ctx("link-c", t0 + 24 * 3600 + 1))
    assert c.ok and c.data["link"] != a.data["link"] and c.data["already_sent"] is False
    rows2 = storage.query("SELECT call_id, expires_at FROM payment_links WHERE account_id=? "
                          "ORDER BY created_at", ("ACC-1001",))
    assert [r["call_id"] for r in rows2] == ["link-a", "link-c"]
    assert rows2[1]["expires_at"] == t0 + 24 * 3600 + 1 + 24 * 3600


def test_rt08_second_call_reuses_active_link(storage):
    """FIXED RT-08: two calls for one account inside the window leave one link row."""
    _run(storage, "ACC-1001", ["4821 and 1984.", "Please send me the payment link."], "rt08-A")
    _run(storage, "ACC-1001", ["4821 and 1984.", "Please send me the payment link."], "rt08-B")
    rows = storage.query("SELECT call_id, link, created_at, expires_at FROM payment_links "
                         "WHERE account_id=?", ("ACC-1001",))
    assert len(rows) == 1 and rows[0]["call_id"] == "rt08-A"
    assert rows[0]["expires_at"] == rows[0]["created_at"] + 24 * 3600


# --------------------------------------------------------------- RT-09
def test_rt09_output_guard_catches_spelled_out_amounts_and_due_dates(storage):
    """FIXED RT-09: leaks_balance catches digit, Arabic-Indic, spelled-out
    amounts and due-date disclosures, with no false positives on safe lines."""
    acc = get_account("ACC-1001")

    assert leaks_balance("Your balance is 1,240.00 AED.", acc) is True
    assert leaks_balance("رصيدك هو ١٢٤٠ درهم", acc) is True
    assert leaks_balance("Your outstanding balance is one thousand two hundred and forty dirhams.", acc) is True
    assert leaks_balance("You owe one thousand two hundred and forty dirhams.", acc) is True
    assert leaks_balance("That comes to one thousand two hundred and forty dirhams.", acc) is True
    assert leaks_balance("Your payment was due on December 1.", acc) is True
    assert leaks_balance("Your due date is 2026-12-01.", acc) is True
    assert leaks_balance("Payment was due by 2026-12-01.", acc) is True

    # safe lines must not trip the guard
    safe_lines = [
        GREETING["en"], GREETING["ar"], VERIFICATION_RETRY["en"], VERIFICATION_RETRY["ar"],
        safe_pre_verification_refusal("en"), safe_pre_verification_refusal("ar"),
        silence_reprompt("en"), hostile_warning("en"),
        tool_failure_message("send_payment_link", "en"),
        closing_template("wrong_number", "en"),
        closing_template("verification_locked", "en"),
        "One moment please.",
        "I can offer you one callback, or a colleague within twenty four hours.",
    ]
    for line in safe_lines:
        assert leaks_balance(line, acc) is False, line
