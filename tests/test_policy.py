"""Policy guardrail tests: 14-day / 20% promise-to-pay rule + tool enforcement."""
import asyncio

from conftest import make_agent
from voiceagent.accounts import get_account
from voiceagent.policy import check_ptp_policy, max_policy_date
from voiceagent.tools import ToolContext

CALL_DATE = "2026-12-28"


def test_boundary_accepts_exactly_14_days_and_20_pct():
    acc = get_account("ACC-1001")  # balance 1,240.00 -> min 248.00
    assert acc.min_ptp_cents == 24800
    assert max_policy_date(CALL_DATE) == "2027-01-11"
    v = check_ptp_policy(acc, 24800, "2027-01-11", CALL_DATE)
    assert v.ok is True and v.reason_code == "ok"


def test_rejects_date_beyond_14_days():
    acc = get_account("ACC-1001")
    v = check_ptp_policy(acc, 30000, "2027-01-12", CALL_DATE)
    assert v.ok is False
    assert v.reason_code == "ptp_date_beyond_14_days"


def test_rejects_amount_below_20_pct():
    acc = get_account("ACC-1001")
    v = check_ptp_policy(acc, 24799, "2027-01-05", CALL_DATE)
    assert v.ok is False
    assert v.reason_code == "ptp_amount_below_20pct"


def test_rejects_both_and_past_and_over_outstanding():
    acc = get_account("ACC-1001")
    v = check_ptp_policy(acc, 10000, "2027-01-20", CALL_DATE)
    assert v.ok is False and "ptp_date_beyond_14_days" in v.reason_code and "ptp_amount_below_20pct" in v.reason_code
    v_past = check_ptp_policy(acc, 30000, "2026-12-27", CALL_DATE)
    assert v_past.ok is False and v_past.reason_code == "date_in_past"
    v_over = check_ptp_policy(acc, acc.balance_cents + 100, "2027-01-05", CALL_DATE)
    assert v_over.ok is False and v_over.reason_code == "ptp_amount_exceeds_outstanding"


def test_supervisor_flag_allows_exception_but_never_over_outstanding():
    acc = get_account("ACC-1002")  # supervisor_flag=True, balance 860.50 -> min 172.10
    assert acc.supervisor_flag is True
    v = check_ptp_policy(acc, 10000, "2027-01-20", CALL_DATE)
    assert v.ok is True and v.supervisor_exception is True and v.reason_code == "ok_supervisor_exception"
    v_over = check_ptp_policy(acc, acc.balance_cents + 1, "2027-01-20", CALL_DATE)
    assert v_over.ok is False


def test_tool_refuses_out_of_policy_and_writes_no_promise(storage):
    acc = get_account("ACC-1001")
    from voiceagent.tools import ToolRegistry

    registry = ToolRegistry(storage)
    ctx = ToolContext(call_id="p1", account=acc, verified=True, call_date=CALL_DATE,
                      language="en", storage=storage)
    bad = registry.execute("log_promise_to_pay",
                           {"account_id": acc.account_id, "date": "2027-01-20", "amount_cents": 30000}, ctx)
    assert bad.ok is False
    assert bad.error["code"] == "policy_rejected"
    assert bad.error["reason"] == "ptp_date_beyond_14_days"
    assert bad.error["details"]["max_date"] == "2027-01-11"
    assert bad.error["details"]["min_amount_cents"] == 24800
    assert storage.count_promises("p1") == 0

    good = registry.execute("log_promise_to_pay",
                            {"account_id": acc.account_id, "date": "2027-01-05", "amount_cents": 30000}, ctx)
    assert good.ok is True
    assert good.data["idempotent_replay"] is False
    row = storage.get_promise("p1")
    assert row["amount_cents"] == 30000 and row["date_iso"] == "2027-01-05"


def test_tool_schema_validation_errors(storage):
    from voiceagent.tools import ToolRegistry

    acc = get_account("ACC-1001")
    reg = ToolRegistry(storage)
    ctx = ToolContext(call_id="v1", account=acc, verified=True, call_date=CALL_DATE,
                      language="en", storage=storage)
    # missing required field
    r = reg.execute("log_promise_to_pay", {"account_id": acc.account_id, "amount_cents": 30000}, ctx)
    assert r.ok is False and r.error["code"] == "validation_error" and r.error["field"] == "date"
    # wrong type
    r2 = reg.execute("log_promise_to_pay",
                     {"account_id": acc.account_id, "date": "2027-01-05", "amount_cents": "300"}, ctx)
    assert r2.ok is False and r2.error["code"] == "validation_error"
    # account mismatch (well-formed id for a different account)
    r3 = reg.execute("send_payment_link", {"account_id": "ACC-9999"}, ctx)
    assert r3.ok is False and r3.error["code"] == "account_mismatch"
    # unknown tool
    r4 = reg.execute("do_something_else", {}, ctx)
    assert r4.ok is False and r4.error["code"] == "unknown_tool"
    # wrong enum
    r5 = reg.execute("send_payment_link", {"account_id": acc.account_id, "channel": "fax"}, ctx)
    assert r5.ok is False and r5.error["code"] == "validation_error"
    # all calls logged with timestamps
    rows = storage.query("SELECT * FROM tool_calls WHERE call_id=?", ("v1",))
    assert len(rows) == 5 and all(r["ts"] is not None for r in rows)


def test_agent_refuses_out_of_policy_ptp_and_explains_limits(storage):
    agent, acc = make_agent(storage)

    async def go():
        await agent.opening()
        prep1 = await agent.prepare_turn("4821, born 1984.", 0)
        t = agent.apply_decision(prep1)
        t = await agent.finalize(prep1, t)
        prep2 = await agent.prepare_turn("I can pay 100 dirhams on January 20th.", 1)
        t2 = agent.apply_decision(prep2)
        t2 = await agent.finalize(prep2, t2)
        return t2

    t2 = asyncio.run(go())
    assert agent.state.value == "negotiating"  # not closed: caller can still negotiate
    assert storage.count_promises("test-call") == 0
    assert "14 days" in t2.say and "20%" in t2.say
    assert "callback" in t2.say.lower()
    assert any(tc.name == "log_promise_to_pay" and not tc.ok and tc.error_code == "policy_rejected"
               for tc in t2.tool_calls)
