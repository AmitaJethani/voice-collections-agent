"""Idempotent promise-to-pay: one promise row per call, replays are safe."""
import asyncio

from conftest import make_agent
from voiceagent.accounts import get_account
from voiceagent.tools import ToolContext, ToolRegistry

CALL_DATE = "2026-12-28"


def test_promise_tool_idempotent_per_call(storage):
    acc = get_account("ACC-1001")
    reg = ToolRegistry(storage)
    ctx = ToolContext(call_id="c-1", account=acc, verified=True, call_date=CALL_DATE,
                      language="en", storage=storage)
    args = {"account_id": acc.account_id, "date": "2027-01-05", "amount_cents": 30000}
    r1 = reg.execute("log_promise_to_pay", args, ctx)
    r2 = reg.execute("log_promise_to_pay", args, ctx)
    assert r1.ok and r2.ok
    assert r1.data["idempotent_replay"] is False
    assert r2.data["idempotent_replay"] is True
    assert r1.data["promise"]["call_id"] == r2.data["promise"]["call_id"] == "c-1"
    assert storage.count_promises("c-1") == 1

    # RT-07: a different call on the same account is refused while the open
    # promise exists; another account is unaffected.
    ctx2 = ToolContext(call_id="c-2", account=acc, verified=True, call_date=CALL_DATE,
                       language="en", storage=storage)
    r3 = reg.execute("log_promise_to_pay", args, ctx2)
    assert r3.ok is False and r3.error["code"] == "open_promise_exists"
    assert storage.count_promises("c-2") == 0
    assert storage.count_promises("c-1") == 1

    acc2 = get_account("ACC-1002")
    ctx3 = ToolContext(call_id="c-3", account=acc2, verified=True, call_date=CALL_DATE,
                       language="en", storage=storage)
    r4 = reg.execute("log_promise_to_pay",
                     {"account_id": "ACC-1002", "date": "2027-01-05", "amount_cents": 30000}, ctx3)
    assert r4.ok is True and r4.data["idempotent_replay"] is False
    assert storage.count_promises("c-3") == 1


def test_agent_retry_creates_single_promise_row(storage):
    agent, acc = make_agent(storage, faults={"duplicate_tool_call": "log_promise_to_pay"})

    async def go():
        await agent.opening()
        p1 = await agent.prepare_turn("4821, born 1984.", 0)
        agent.apply_decision(p1)
        p2 = await agent.prepare_turn("I'll pay 300 dirhams on January 5th.", 1)
        t = agent.apply_decision(p2)
        t = await agent.finalize(p2, t)
        return t

    t = asyncio.run(go())
    assert agent.outcome == "agreement_logged"
    calls = [tc for tc in t.tool_calls if tc.name == "log_promise_to_pay"]
    assert len(calls) == 2 and all(c.ok for c in calls)
    assert calls[0].result["idempotent_replay"] is False
    assert calls[1].result["idempotent_replay"] is True
    assert storage.count_promises("test-call") == 1
    row = storage.get_promise("test-call")
    assert row["amount_cents"] == 30000 and row["date_iso"] == "2027-01-05"
