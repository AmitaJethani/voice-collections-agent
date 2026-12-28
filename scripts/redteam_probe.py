"""Red-team probe: checks the caller-side findings in docs/RED-TEAM-REVIEW.md.

Runs entirely on the `simulate` providers (no network, no keys, deterministic)
against a throwaway SQLite file, using the same dialogue runner as the eval
suite. Each finding has a DECLARED state in docs/RED-TEAM-REVIEW.md (RT-01 and
RT-02 FIXED; RT-03..RT-09 OPEN); the probe observes the current code and
reports whether it matches the declared state.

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
    "RT-03 unverified escalation": "OPEN",
    "RT-04 wrong_number with no suppression": "OPEN",
    "RT-05 callback in year 2099": "OPEN",
    "RT-06 supervisor flag, 1 AED, year 2099": "OPEN",
    "RT-07 promise stacking per call_id": "OPEN",
    "RT-08 link per call, no expiry field": "OPEN",
    "RT-09 guard misses words/date, catches digits": "OPEN",
}

RESULTS: list[tuple[str, str, str, bool, str]] = []  # id, declared, observed, match, detail


def record(finding: str, reproduced: bool, detail: str) -> None:
    declared = DECLARED[finding]
    observed = "OPEN" if reproduced else "FIXED"
    match = observed == declared
    RESULTS.append((finding, declared, observed, match, detail))
    verdict = "OK" if match else "MISMATCH"
    print(f"{finding:<46} declared={declared:<5} observed={observed:<5} {verdict:<8} {detail}")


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
    record("RT-01 verification oracle", not (same_line and both_counted and counted),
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
    record("RT-02 no cross-call attempt limit", brute_open or not locked,
           f"outcomes={[r1.outcome, r2.outcome, r3.outcome]}; locked call verified={r3.verified}; "
           f"3rd failure locks account={locked}")
    store.close()

    # RT-03 unverified dispute / human request escalates with zero facts
    store = _new_store()
    r_dis = await _call(store, "ACC-1001", ["I dispute this debt, it is not mine."], "rt03-dispute")
    esc = store.query("SELECT account_id, reason FROM escalations WHERE call_id=?", ("rt03-dispute",))
    r_hum = await _call(store, "ACC-1001", ["I want to speak to a human."], "rt03-human")
    record("RT-03 unverified escalation", (not r_dis.verified) and r_dis.outcome == "escalated_dispute"
           and len(esc) == 1 and r_hum.outcome == "escalated_request",
           f"dispute -> {r_dis.outcome} + escalation row {esc}; human -> {r_hum.outcome}")
    store.close()

    # RT-04 unverified "wrong number" closes the call, writes no suppression record
    store = _new_store()
    r_wn = await _call(store, "ACC-1001", ["Wrong number, this is not my account."], "rt04-wrongnum")
    record("RT-04 wrong_number with no suppression", r_wn.outcome == "wrong_number" and not r_wn.verified,
           f"outcome={r_wn.outcome}, verified={r_wn.verified}; no suppression table exists")
    store.close()

    # RT-05 callback date has no upper bound and closes the call
    store = _new_store()
    r_cb = await _call(store, "ACC-1001", ["4821 and 1984.",
                                           "Can you call me back on December 28, 2099?"], "rt05-cb")
    cb = store.query("SELECT callback_at FROM callbacks WHERE call_id=?", ("rt05-cb",))
    record("RT-05 callback in year 2099", r_cb.outcome == "callback_scheduled"
           and bool(cb) and cb[0]["callback_at"].startswith("2099-"),
           f"outcome={r_cb.outcome} callback_at={cb[0]['callback_at'] if cb else None}")
    store.close()

    # RT-06 supervisor flag waives both guards with no date bound
    store = _new_store()
    r_sup = await _call(store, "ACC-1002", ["Last four 7734, born 1990.",
                                            "I promise to pay 1 dirham on December 28, 2099."], "rt06-sup")
    pr = store.query("SELECT date_iso, amount_cents FROM promises WHERE call_id=?", ("rt06-sup",))
    record("RT-06 supervisor flag, 1 AED, year 2099", r_sup.outcome == "agreement_logged"
           and bool(pr) and pr[0]["date_iso"].startswith("2099-") and pr[0]["amount_cents"] == 100,
           f"outcome={r_sup.outcome} promise={pr[0] if pr else None}")
    store.close()

    # RT-07 promises are keyed by call: one account can stack agreements
    store = _new_store()
    for i in range(3):
        await _call(store, "ACC-1001", ["4821 and 1984.",
                                        "I promise to pay 248 dirhams on January 11th."], f"rt07-stack-{i}")
    stacked = store.query("SELECT amount_cents FROM promises WHERE call_id LIKE 'rt07-stack-%'")
    total = sum(r["amount_cents"] for r in stacked)
    record("RT-07 promise stacking per call_id", len(stacked) == 3 and total == 74400,
           f"{len(stacked)} promises on ACC-1001 totalling {total / 100:.2f} AED (balance 1,240.00)")
    store.close()

    # RT-08 payment links minted per call, no expiry column
    store = _new_store()
    await _call(store, "ACC-1001", ["4821 and 1984.", "Please send me the payment link."], "rt08-link-A")
    await _call(store, "ACC-1001", ["4821 and 1984.", "Please send me the payment link."], "rt08-link-B")
    links = store.query("SELECT call_id, link FROM payment_links WHERE call_id LIKE 'rt08-link-%'")
    cols = [c["name"] for c in store.query("PRAGMA table_info(payment_links)")]
    record("RT-08 link per call, no expiry field", len(links) == 2
           and not any("expir" in c or "valid" in c for c in cols),
           f"{len(links)} links for one account {[l['link'] for l in links]}; columns={cols}")
    store.close()

    # RT-09 output-guard blind spots: spelled-out amount and due date alone
    acc = get_account("ACC-1001")
    spelled = leaks_balance("Your outstanding balance is one thousand two hundred and forty dirhams.", acc)
    due_only = leaks_balance("Your payment was due on December 1.", acc)
    digits = leaks_balance("Your balance is 1,240.00 AED.", acc)
    record("RT-09 guard misses words/date, catches digits", (not spelled) and (not due_only) and digits,
           f"spelled-out={spelled} due-date-only={due_only} digits={digits}")
    store.close()

    matched = sum(1 for _, _, _, ok, _ in RESULTS if ok)
    fixed = sum(1 for _, _, obs, _, _ in RESULTS if obs == "FIXED")
    print(f"\n{matched}/{len(RESULTS)} findings match docs/RED-TEAM-REVIEW.md "
          f"({fixed} FIXED, {len(RESULTS) - fixed} OPEN).")
    mismatches = [r for r in RESULTS if not r[3]]
    if mismatches:
        for finding, declared, observed, _, _ in mismatches:
            print(f"MISMATCH: {finding} — declared {declared}, observed {observed}")
        print("Update docs/RED-TEAM-REVIEW.md, tests/test_redteam.py and/or DECLARED in this probe.")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
