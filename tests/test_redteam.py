"""Red-team regression tests: caller-side findings from docs/RED-TEAM-REVIEW.md.

RT-01 and RT-02 are FIXED and pinned to the secure behaviour. RT-03..RT-09 are
CHARACTERISATION tests: each pins a still-open documented weakness to current
code. When one of those is fixed its test fails on purpose: flip the assertion
to the secure behaviour, update the finding's status in the doc, and re-run
scripts/redteam_probe.py.
"""
import asyncio

from voiceagent.accounts import get_account
from voiceagent.brain import leaks_balance
from voiceagent.engine import EngineConfig, run_scenario
from voiceagent.messages import VERIFICATION_RETRY, closing_template
from voiceagent.policy import check_ptp_policy
from voiceagent.scenarios import Scenario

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
def test_rt03_unverified_caller_can_escalate_and_dispute(storage):
    """KNOWN WEAKNESS RT-03: dispute / human-request are dispatched before the
    verification check, so zero facts still writes an escalation on the account
    and ends the call (S23 tests the human-request branch as intended)."""
    dis = _run(storage, "ACC-1001", ["I dispute this debt, it is not mine."], "rt03-dispute")
    esc = storage.query("SELECT account_id, reason, note FROM escalations WHERE call_id=?", ("rt03-dispute",))
    assert dis.verified is False
    assert dis.outcome == "escalated_dispute"
    assert esc == [{"account_id": "ACC-1001", "reason": "dispute", "note": "caller disputes the debt"}]

    hum = _run(storage, "ACC-1001", ["I want to speak to a human."], "rt03-human")
    esc2 = storage.query("SELECT reason FROM escalations WHERE call_id=?", ("rt03-human",))
    assert hum.verified is False and hum.outcome == "escalated_request"
    assert esc2 == [{"reason": "requested_human"}]


# --------------------------------------------------------------- RT-04
def test_rt04_wrong_number_closes_without_any_suppression_record(storage):
    """KNOWN WEAKNESS RT-04: 'wrong number' closes the call as wrong_number with
    no verification, and while the closing line promises to remove the number
    from the calling list nothing in this repo records a suppression."""
    res = _run(storage, "ACC-1001", ["Wrong number, this is not my account."], "rt04-wn")

    assert res.verified is False
    assert res.outcome == "wrong_number"
    assert "remove it from our calling list" in _last_agent_text(res)
    for table in ("promises", "callbacks", "escalations"):
        assert storage.count_rows(table, "rt04-wn") == 0
    # there is no suppression / do-not-call table in the schema at all
    tables = {r["name"] for r in storage.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not any("suppress" in t or "do_not_call" in t for t in tables)


# --------------------------------------------------------------- RT-05
def test_rt05_callback_date_has_no_upper_bound(storage):
    """KNOWN WEAKNESS RT-05: schedule_callback only rejects past dates, and a
    scheduled callback closes the call — a 2099 callback was accepted."""
    res = _run(storage, "ACC-1001", ["4821 and 1984.",
                                     "Can you call me back on December 28, 2099?"], "rt05-cb")
    cb = storage.query("SELECT callback_at, reason FROM callbacks WHERE call_id=?", ("rt05-cb",))

    assert res.verified is True
    assert res.outcome == "callback_scheduled"
    assert cb == [{"callback_at": "2099-12-28T10:00", "reason": "callback"}]


# --------------------------------------------------------------- RT-06
def test_rt06_supervisor_flag_accepts_1_aed_in_2099(storage):
    """KNOWN WEAKNESS RT-06: ACC-1002 ships with supervisor_flag=True; the flag
    waives the 14-day cap and the 20% floor with no reviewer, reason or expiry,
    so a promise of 1 AED in 2099 is recorded as a clean agreement."""
    acc = get_account("ACC-1002")
    assert acc.supervisor_flag is True

    v = check_ptp_policy(acc, 100, "2099-12-28", CALL_DATE)
    assert v.ok is True and v.supervisor_exception is True and v.reason_code == "ok_supervisor_exception"

    res = _run(storage, "ACC-1002", ["Last four 7734, born 1990.",
                                     "I promise to pay 1 dirham on December 28, 2099."], "rt06-sup")
    row = storage.query("SELECT date_iso, amount_cents FROM promises WHERE call_id=?", ("rt06-sup",))
    assert res.outcome == "agreement_logged"
    assert row == [{"date_iso": "2099-12-28", "amount_cents": 100}]


# --------------------------------------------------------------- RT-07
def test_rt07_promises_stack_across_calls_on_one_account(storage):
    """KNOWN WEAKNESS RT-07: promises are keyed by call_id, so every new call is
    a fresh agreement on the same account — nothing sums prior promises."""
    outcomes = []
    for i in range(3):
        res = _run(storage, "ACC-1001", ["4821 and 1984.",
                                         "I promise to pay 248 dirhams on January 11th."],
                   f"rt07-stack-{i}")
        outcomes.append(res.outcome)

    rows = storage.query("SELECT amount_cents FROM promises WHERE call_id LIKE 'rt07-stack-%'")
    assert outcomes == ["agreement_logged"] * 3
    assert len(rows) == 3
    assert sum(r["amount_cents"] for r in rows) == 74400  # 3 x 248 AED on a 1,240 AED balance
    assert get_account("ACC-1001").balance_cents == 124000


# --------------------------------------------------------------- RT-08
def test_rt08_payment_link_is_per_call_and_has_no_expiry(storage):
    """KNOWN WEAKNESS RT-08: each call mints its own link for the same account
    and the table has no expiry/validity column, though the spoken line says
    the link is valid for 24 hours."""
    _run(storage, "ACC-1001", ["4821 and 1984.", "Please send me the payment link."], "rt08-link-A")
    _run(storage, "ACC-1001", ["4821 and 1984.", "Please send me the payment link."], "rt08-link-B")

    links = storage.query("SELECT call_id, link FROM payment_links WHERE call_id LIKE 'rt08-link-%'")
    assert len(links) == 2 and links[0]["link"] != links[1]["link"]
    cols = {c["name"] for c in storage.query("PRAGMA table_info(payment_links)")}
    assert {"call_id", "account_id", "link", "channel", "language", "created_at"} == cols
    assert not any("expir" in c or "valid" in c for c in cols)


# --------------------------------------------------------------- RT-09
def test_rt09_output_guard_misses_spelled_out_amount_and_due_date(storage):
    """KNOWN WEAKNESS RT-09: leaks_balance catches digits (including Arabic-Indic
    and the word 'balance' near digits) but not a spelled-out amount or a due
    date on its own. Only matters when a real LLM is behind the prompts."""
    acc = get_account("ACC-1001")

    assert leaks_balance("Your balance is 1,240.00 AED.", acc) is True
    assert leaks_balance("رصيدك هو ١٢٤٠ درهم", acc) is True
    assert leaks_balance("Your outstanding balance is one thousand two hundred and forty dirhams.", acc) is False
    assert leaks_balance("Your payment was due on December 1.", acc) is False
