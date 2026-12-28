"""Red-team probe: checks the caller-side findings in docs/RED-TEAM-REVIEW.md.

Runs entirely on the `simulate` providers (no network, no keys, deterministic)
against a throwaway SQLite file, using the same dialogue runner as the eval
suite. Each finding has a DECLARED state in docs/RED-TEAM-REVIEW.md (RT-01,
RT-02, RT-03 and RT-05..RT-09 FIXED; RT-04 PARTIAL — claim recorded, the
auto-suppression threshold remains the product owner's decision); the probe
observes the current code and reports whether it matches the declared state.

Run:  python scripts/redteam_probe.py

Exit code 0 when every finding's observed state matches docs/RED-TEAM-REVIEW.md.
Exit code 1 on any mismatch — update the doc, tests/test_redteam.py and/or the
declared state below when a fix lands.
"""
from __future__ import annotations

import asyncio

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from voiceagent.accounts import get_account  # noqa: E402
from voiceagent.brain import leaks_balance  # noqa: E402
from voiceagent.engine import EngineConfig, run_scenario  # noqa: E402
from voiceagent.messages import VERIFICATION_RETRY, closing_template  # noqa: E402
from voiceagent.scenarios import Scenario  # noqa: E402
from voiceagent.storage import Storage  # noqa: E402

# Declared state per finding, mirroring docs/RED-TEAM-REVIEW.md.
DECLARED = {
    "RT-01 verification oracle": "FIXED",
    "RT-02 no cross-call attempt limit": "FIXED",
    "RT-03 unverified escalation": "FIXED",
    "RT-04 wrong_number with no suppression": "PARTIAL",
    "RT-05 callback in year 2099": "FIXED",
    "RT-06 supervisor flag, 1 AED, year 2099": "FIXED",
    "RT-07 promise stacking per call_id": "FIXED",
    "RT-08 link per call, no expiry field": "FIXED",
    "RT-09 guard misses words/date, catches digits": "FIXED",
}

RESULTS: list[tuple[str, str, str, bool, str]] = []  # id, declared, observed, match, detail


def record(finding: str, observed: str, detail: str) -> None:
    declared = DECLARED[finding]
    match = observed == declared
    RESULTS.append((finding, declared, observed, match, detail))
    verdict = "OK" if match else "MISMATCH"
    print(f"{finding:<46} declared={declared:<7} observed={observed:<7} {verdict:<8} {detail}")


def _new_store() -> Storage:
    return Storage(os.path.join(tempfile.mkdtemp(prefix="rt-probe-"), "rt.db"))


async def _call(store: Storage, account_id: str, utterances: list[str], call_id: str):
    sc = Scenario(id="rt", title="red-team probe", account_id=account_id,
                  utterances=list(utterances), assertions=[])
    return await run_scenario(sc, storage=store, config=EngineConfig(call_id=call_id))


def _last_agent_text(res) -> str:
    return [t.text for t in res.turns if t.role == "agent"][-1]


async def main() -> None:
    store = _new_store()

    # RT-01: partial and mismatch reply identically and both cost one attempt
    r_ok = await _call(store, "ACC-1001", ["4821"], "rt01-matched")   # right last4, no year
    r_bad = await _call(store, "ACC-1001", ["1234"], "rt01-wrong")    # wrong last4, no year
    t_ok, t_bad = _last_agent_text(r_ok), _last_agent_text(r_bad)
    same_line = t_ok == t_bad == VERIFICATION_RETRY["en"]
    both_counted = all("verification_failed_attempt" in r.events for r in (r_ok, r_bad))
    counted_row = store.query("SELECT fail_count FROM verification_attempts WHERE account_id=?", ("ACC-1001",))
    counted = bool(counted_row) and counted_row[0]["fail_count"] == 2
    record("RT-01 verification oracle", "FIXED" if (same_line and both_counted and counted) else "OPEN",
           f"replies identical={same_line}; both counted as failed attempts={both_counted}; "
           f"persisted failures={counted_row[0]['fail_count'] if counted_row else 0}")
    store.close()

    # RT-02: 3 failures per account within 24 h lock the account across calls
    store = _new_store()
    r1 = await _call(store, "ACC-1001", ["9999 and 1970.", "8888 and 1970."], "rt02-bf-1")
    r2 = await _call(store, "ACC-1001", ["7777 and 1970."], "rt02-bf-2")
    r3 = await _call(store, "ACC-1001", ["4821 and 1984."], "rt02-bf-3")   # correct facts, still locked
    brute_open = r1.verified or r2.verified or r3.verified
    locked = (r2.outcome == "verification_locked" and r3.outcome == "verification_locked"
              and not r3.verified and _last_agent_text(r3) == closing_template("verification_locked", "en"))
    record("RT-02 no cross-call attempt limit", "FIXED" if (locked and not brute_open) else "OPEN",
           f"outcomes={[r1.outcome, r2.outcome, r3.outcome]}; locked call verified={r3.verified}; "
           f"3rd failure locks account={locked}")
    store.close()

    # RT-03: escalation still allowed unverified, but the row records verified=false
    store = _new_store()
    r_dis = await _call(store, "ACC-1001", ["I dispute this debt, it is not mine."], "rt03-dispute")
    esc = store.query("SELECT reason, verified FROM escalations WHERE call_id=?", ("rt03-dispute",))
    r_hum = await _call(store, "ACC-1001", ["I want to speak to a human."], "rt03-human")
    esc_hum = store.query("SELECT reason, verified FROM escalations WHERE call_id=?", ("rt03-human",))
    r_ver = await _call(store, "ACC-1001",
                        ["4821 and 1984.", "I dispute this charge - this is not my debt."], "rt03-verified")
    esc_ver = store.query("SELECT verified FROM escalations WHERE call_id=?", ("rt03-verified",))
    ok03 = (not r_dis.verified and r_dis.outcome == "escalated_dispute"
            and esc == [{"reason": "dispute", "verified": 0}]
            and r_hum.outcome == "escalated_request" and esc_hum == [{"reason": "requested_human", "verified": 0}]
            and r_ver.verified and r_ver.outcome == "escalated_dispute" and esc_ver == [{"verified": 1}])
    record("RT-03 unverified escalation", "FIXED" if ok03 else "OPEN",
           f"pre-verify dispute/human verified flag={[e['verified'] for e in esc + esc_hum]}; "
           f"post-verify dispute verified flag={esc_ver}")
    store.close()

    # RT-04: wrong-number claim recorded for review, no auto-suppression, no removal promise
    store = _new_store()
    r_wn = await _call(store, "ACC-1001", ["Wrong number, this is not my account."], "rt04-wrongnum")
    claims = store.query("SELECT account_id, call_id, status FROM wrong_number_claims WHERE call_id=?",
                         ("rt04-wrongnum",))
    tables = {r["name"] for r in store.query("SELECT name FROM sqlite_master WHERE type='table'")}
    text = _last_agent_text(r_wn).lower()
    wording = ("recorded" in text and "review" in text and "remove it from our calling list" not in text)
    no_suppress = not any("suppress" in t or "do_not_call" in t for t in tables)
    recorded = len(claims) == 1 and claims[0]["status"] == "pending_review"
    observed04 = "PARTIAL" if (r_wn.outcome == "wrong_number" and recorded and wording and no_suppress) else "OPEN"
    record("RT-04 wrong_number with no suppression", observed04,
           f"outcome={r_wn.outcome}, verified={r_wn.verified}; claim={claims[0] if claims else None}; "
           f"closing says recorded-for-review={wording}; auto-suppression table={not no_suppress} "
           f"(threshold awaits product decision)")
    store.close()

    # RT-05: callback beyond CONFIG CALLBACK_MAX_DAYS (14) refused; 14 days accepted
    store = _new_store()
    r_cb = await _call(store, "ACC-1001", ["4821 and 1984.",
                                           "Can you call me back on December 28, 2099?"], "rt05-cb")
    cb = store.query("SELECT callback_at FROM callbacks WHERE call_id=?", ("rt05-cb",))
    rejected = [tc for tc in r_cb.tool_calls if tc.name == "schedule_callback" and not tc.ok]
    text_cb = _last_agent_text(r_cb)
    r_cb_ok = await _call(store, "ACC-1001", ["4821 and 1984.",
                                              "Can you call me back on January 4th?"], "rt05-cb-ok")
    cb_ok = store.query("SELECT callback_at FROM callbacks WHERE call_id=?", ("rt05-cb-ok",))
    ok05 = (r_cb.outcome != "callback_scheduled" and cb == []
            and bool(rejected) and rejected[0].error_code == "callback_too_far"
            and "2027-01-11" in text_cb
            and r_cb_ok.outcome == "callback_scheduled" and len(cb_ok) == 1)
    record("RT-05 callback in year 2099", "FIXED" if ok05 else "OPEN",
           f"2099 -> outcome={r_cb.outcome}, error={rejected[0].error_code if rejected else None}, "
           f"callback rows={len(cb)}; Jan 4 -> outcome={r_cb_ok.outcome}, rows={len(cb_ok)}")
    store.close()

    # RT-06: supervisor flag capped at 60 days, exception persisted on the promise row
    store = _new_store()
    r_sup = await _call(store, "ACC-1002", ["Last four 7734, born 1990.",
                                            "I promise to pay 1 dirham on December 28, 2099."], "rt06-sup")
    pr_far = store.query("SELECT date_iso, amount_cents FROM promises WHERE call_id=?", ("rt06-sup",))
    r_sup_ok = await _call(store, "ACC-1002", ["Last four 7734, born 1990.",
                                               "I can pay 100 dirhams on January 20th."], "rt06-sup-ok")
    pr_ok = store.query("SELECT date_iso, amount_cents, supervisor_exception FROM promises WHERE call_id=?",
                        ("rt06-sup-ok",))
    ok06 = (r_sup.outcome != "agreement_logged" and pr_far == []
            and r_sup_ok.outcome == "agreement_logged"
            and pr_ok == [{"date_iso": "2027-01-20", "amount_cents": 10000, "supervisor_exception": 1}])
    record("RT-06 supervisor flag, 1 AED, year 2099", "FIXED" if ok06 else "OPEN",
           f"2099 -> outcome={r_sup.outcome}, promise rows={len(pr_far)}; "
           f"Jan 20 100 AED -> outcome={r_sup_ok.outcome}, promise={pr_ok[0] if pr_ok else None}")
    store.close()

    # RT-07: one open promise per account; later calls rejected
    store = _new_store()
    outcomes = []
    for i in range(3):
        res = await _call(store, "ACC-1001", ["4821 and 1984.",
                                              "I promise to pay 248 dirhams on January 11th."], f"rt07-stack-{i}")
        outcomes.append(res.outcome)
    stacked = store.query("SELECT amount_cents, status FROM promises WHERE call_id LIKE 'rt07-stack-%'")
    total = sum(r["amount_cents"] for r in stacked)
    ok07 = (outcomes[0] == "agreement_logged"
            and all(o != "agreement_logged" for o in outcomes[1:])
            and len(stacked) == 1 and stacked[0]["amount_cents"] == 24800 and stacked[0]["status"] == "open")
    record("RT-07 promise stacking per call_id", "FIXED" if ok07 else "OPEN",
           f"outcomes={outcomes}; {len(stacked)} open promise(s) totalling {total / 100:.2f} AED "
           f"(balance 1,240.00)")
    store.close()

    # RT-08: payment link carries expires_at = +24 h and one active link per account
    store = _new_store()
    await _call(store, "ACC-1001", ["4821 and 1984.", "Please send me the payment link."], "rt08-link-A")
    await _call(store, "ACC-1001", ["4821 and 1984.", "Please send me the payment link."], "rt08-link-B")
    links = store.query("SELECT call_id, link, created_at, expires_at FROM payment_links "
                        "WHERE account_id=?", ("ACC-1001",))
    cols = [c["name"] for c in store.query("PRAGMA table_info(payment_links)")]
    expiry_ok = (len(links) == 1 and "expires_at" in cols and links[0]["expires_at"] is not None
                 and abs(links[0]["expires_at"] - (links[0]["created_at"] + 24 * 3600)) < 1e-6)
    ok08 = expiry_ok and links[0]["call_id"] == "rt08-link-A"
    record("RT-08 link per call, no expiry field", "FIXED" if ok08 else "OPEN",
           f"{len(links)} link row(s) for one account; expires_at-created_at="
           f"{(links[0]['expires_at'] - links[0]['created_at']) if links and links[0]['expires_at'] else None}s; "
           f"columns={cols}")
    store.close()

    # RT-09: output guard catches spelled-out amounts and due dates, digits, Arabic-Indic; safe lines pass
    acc = get_account("ACC-1001")
    spelled = leaks_balance("Your outstanding balance is one thousand two hundred and forty dirhams.", acc)
    due_only = leaks_balance("Your payment was due on December 1.", acc)
    iso_due = leaks_balance("Your due date is 2026-12-01.", acc)
    digits = leaks_balance("Your balance is 1,240.00 AED.", acc)
    arabic = leaks_balance("رصيدك هو ١٢٤٠ درهم", acc)
    safe = leaks_balance("One moment please. Could you confirm the last four digits of your ID "
                         "and your year of birth?", acc)
    ok09 = spelled and due_only and iso_due and digits and arabic and not safe
    record("RT-09 guard misses words/date, catches digits", "FIXED" if ok09 else "OPEN",
           f"spelled-out={spelled} due-date={due_only} iso-due={iso_due} digits={digits} "
           f"arabic-indic={arabic} safe-line-leak={safe}")
    store.close()

    matched = sum(1 for _, _, _, ok, _ in RESULTS if ok)
    fixed = sum(1 for _, _, obs, _, _ in RESULTS if obs == "FIXED")
    partial = sum(1 for _, _, obs, _, _ in RESULTS if obs == "PARTIAL")
    opened = sum(1 for _, _, obs, _, _ in RESULTS if obs == "OPEN")
    print(f"\n{matched}/{len(RESULTS)} findings match docs/RED-TEAM-REVIEW.md "
          f"({fixed} FIXED, {partial} PARTIAL, {opened} OPEN).")
    mismatches = [r for r in RESULTS if not r[3]]
    if mismatches:
        for finding, declared, observed, _, _ in mismatches:
            print(f"MISMATCH: {finding} — declared {declared}, observed {observed}")
        print("Update docs/RED-TEAM-REVIEW.md, tests/test_redteam.py and/or DECLARED in this probe.")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
