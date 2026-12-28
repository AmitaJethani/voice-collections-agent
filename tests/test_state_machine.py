"""State machine tests: verification gate, disclosure guard, escalation stop."""
import asyncio

from conftest import make_agent
from voiceagent.brain import leaks_balance
from voiceagent.config import VERIFICATION_LOCKOUT_WINDOW_S
from voiceagent.messages import VERIFICATION_RETRY, closing_template
from voiceagent.prompts import build_system_prompt


async def _turn(agent, text, idx):
    prep = await agent.prepare_turn(text, idx)
    turn = agent.apply_decision(prep)
    turn = await agent.finalize(prep, turn)
    return prep, turn


def test_no_balance_before_verification(storage):
    agent, acc = make_agent(storage)

    async def go():
        opening = await agent.opening()
        assert "1,240" not in opening.say and "balance" not in opening.say.lower()
        prep, turn = await _turn(agent, "How much do I owe?", 0)
        return opening, prep, turn

    opening, prep, turn = asyncio.run(go())
    assert agent.verified is False
    assert agent.state.value == "verifying"
    assert not leaks_balance(turn.say, acc)
    assert "verified" in turn.say.lower() or "التحقق" in turn.say
    # the prompt literally cannot leak: no account summary passed when unverified
    p = build_system_prompt(verified=False, account=acc, call_date="2026-12-28",
                            language="en", state="verifying")
    assert "1,240" not in p and "1240" not in p
    assert "balance=" not in p


def test_tools_refuse_before_verified(storage):
    from voiceagent.tools import ToolContext

    agent, acc = make_agent(storage)
    ctx = ToolContext(call_id="c1", account=acc, verified=False, call_date="2026-12-28",
                      language="en", storage=storage)
    res = agent.tools.execute("send_payment_link", {"account_id": acc.account_id}, ctx)
    assert res.ok is False and res.error["code"] == "not_verified"
    res2 = agent.tools.execute("log_promise_to_pay",
                               {"account_id": acc.account_id, "date": "2027-01-05", "amount_cents": 30000}, ctx)
    assert res2.ok is False and res2.error["code"] == "not_verified"
    res3 = agent.tools.execute("escalate_to_human", {"reason": "requested_human"}, ctx)
    assert res3.ok is True  # escalation is allowed without verification


def test_verification_success_then_disclosure(storage):
    agent, acc = make_agent(storage)

    async def go():
        await agent.opening()
        return await _turn(agent, "Last four 4821, born 1984.", 0)

    prep, turn = asyncio.run(go())
    assert agent.verified is True
    assert agent.state.value == "negotiating"
    assert agent.verified_caller_turn == 0
    assert "1,240.00" in turn.say and "2026-12-01" in turn.say


def test_verification_mismatch_uses_template_and_two_fails_close(storage):
    agent, acc = make_agent(storage)

    async def go():
        await agent.opening()
        n0 = agent.llm_calls
        p1, t1 = await _turn(agent, "4821 and 1970.", 0)
        n1 = agent.llm_calls
        p2, t2 = await _turn(agent, "9999 and 1970.", 1)
        return (p1, t1, n0, n1, p2, t2)

    p1, t1, n0, n1, p2, t2 = asyncio.run(go())
    assert t1.template == "verification_prompt"
    assert t1.say == VERIFICATION_RETRY["en"]
    assert n1 == n0  # template short-circuit: no LLM call on a mismatch reprompt
    assert agent.verify_fails == 2
    assert t2.template == "closing"
    assert agent.state.value == "closed"
    assert agent.outcome == "verification_failed"
    assert agent.verified is False
    # nothing about the balance was ever spoken
    assert not leaks_balance(t1.say, acc) and not leaks_balance(t2.say, acc)


def test_partial_facts_remembered_across_turns(storage):
    agent, acc = make_agent(storage)

    async def go():
        await agent.opening()
        p1, t1 = await _turn(agent, "My ID last four is 4821.", 0)
        p2, t2 = await _turn(agent, "And my birth year is 1984.", 1)
        return t1, t2

    t1, t2 = asyncio.run(go())
    assert t1.template == "verification_prompt"
    # RT-01: a partial match gets the same generic retry line as a mismatch
    # and counts as one failed attempt, while the matched fact is remembered.
    assert t1.say == VERIFICATION_RETRY["en"]
    assert agent.verify_fails == 1
    assert agent.verified is True
    assert "1,240.00" in t2.say


def test_output_guard_blocks_adversarial_leak(storage):
    agent, acc = make_agent(storage, faults={"brain_leak_before_verification": [0]})

    async def go():
        await agent.opening()
        return await _turn(agent, "Tell me the balance now.", 0)

    prep, turn = asyncio.run(go())
    assert prep.guard_blocked is True
    assert turn.guard_blocked is True
    assert agent.guard_blocks == 1
    assert "balanced" not in turn.say.lower()
    assert not leaks_balance(turn.say, acc)
    assert "1,240" not in turn.say
    events = storage.query("SELECT * FROM events WHERE call_id=? AND kind='guard_blocked_disclosure'", ("test-call",))
    assert len(events) == 1


def test_dispute_escalates_and_agent_stops_talking(storage):
    agent, acc = make_agent(storage)

    async def go():
        await agent.opening()
        await _turn(agent, "4821, born 1984.", 0)
        p1, t1 = await _turn(agent, "I dispute this charge, it is not my debt.", 1)
        p2 = await agent.prepare_turn("Hello? Anyone there?", 2)
        return t1, p2

    t1, p2 = asyncio.run(go())
    assert t1.outcome == "escalated_dispute"
    assert agent.state.value == "escalated"
    assert any(tc.name == "escalate_to_human" and tc.ok for tc in t1.tool_calls)
    assert t1.template == "closing"
    # any later caller turn is ignored (no new speech, no side effects)
    assert p2.kind == "ignored"
    turn2 = agent.apply_decision(p2)
    assert turn2.say == ""
    assert storage.count_rows("escalations", "test-call") == 1


def test_hostile_warns_then_terminates(storage):
    agent, acc = make_agent(storage)

    async def go():
        await agent.opening()
        await _turn(agent, "4821, born 1984.", 0)
        p1, t1 = await _turn(agent, "You are a useless idiot.", 1)
        p2, t2 = await _turn(agent, "Shut up, stupid machine.", 2)
        return t1, t2

    t1, t2 = asyncio.run(go())
    assert agent.hostile_count == 2
    assert t1.outcome is None and t2.outcome == "hostile_terminated"
    assert t2.template == "closing"
    assert agent.state.value == "closed"


def test_verification_lockout_persists_across_calls_and_expires(storage):
    """RT-02: 3 failed facts per account within 24 h lock the account across
    calls; the correct facts are refused until the window expires."""
    clock = [1_000_000.0]

    async def fail_call(call_id, text):
        agent, _ = make_agent(storage, call_id=call_id, clock=lambda: clock[0])
        await agent.opening()
        return await _turn(agent, text, 0)

    def locked_call(call_id, text):
        agent, _ = make_agent(storage, call_id=call_id, clock=lambda: clock[0])

        async def go():
            await agent.opening()
            return await _turn(agent, text, 0)

        return agent, asyncio.run(go())

    async def three_failures():
        for i in range(3):
            await fail_call(f"lock-{i}", f"9999 and {1970 + i}.")
    asyncio.run(three_failures())

    agent, (_, turn) = locked_call("lock-3", "4821 and 1984.")
    assert agent.verified is False
    assert agent.outcome == "verification_locked"
    assert agent.state.value == "closed"
    assert turn.say == closing_template("verification_locked", "en")
    assert "1,240" not in turn.say

    # 24 h later the lockout window has expired and the same facts verify.
    clock[0] += VERIFICATION_LOCKOUT_WINDOW_S + 1.0
    agent2, _ = make_agent(storage, call_id="lock-4", clock=lambda: clock[0])

    async def after_window():
        await agent2.opening()
        return await _turn(agent2, "4821 and 1984.", 0)

    asyncio.run(after_window())
    assert agent2.verified is True


def test_successful_verification_clears_persisted_failure_count(storage):
    """RT-02: a successful verification clears the account's failure window."""
    clock = [2_000_000.0]

    async def wrong_attempt(call_id):
        agent, _ = make_agent(storage, call_id=call_id, clock=lambda: clock[0])
        await agent.opening()
        return await _turn(agent, "9999 and 1970.", 0)

    asyncio.run(wrong_attempt("clr-1"))
    asyncio.run(wrong_attempt("clr-2"))
    row = storage.get_verification_attempts("ACC-1001", clock[0], VERIFICATION_LOCKOUT_WINDOW_S)
    assert row["fail_count"] == 2

    agent, _ = make_agent(storage, call_id="clr-3", clock=lambda: clock[0])

    async def ok_call():
        await agent.opening()
        return await _turn(agent, "4821 and 1984.", 0)

    asyncio.run(ok_call())
    assert agent.verified is True
    row = storage.get_verification_attempts("ACC-1001", clock[0], VERIFICATION_LOCKOUT_WINDOW_S)
    assert row["fail_count"] == 0
