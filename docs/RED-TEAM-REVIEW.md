# Red-team review — caller-side attack paths

Reviewer: Software Architect (draft for the repo owner)
Reviewed at: commit `a9e148e`, 2026-12-28. Status updated 2026-12-28: RT-01, RT-02, RT-03 and RT-05..RT-09 are **FIXED**; RT-04 is **PARTIAL** (claim recorded, auto-suppression threshold awaits the product owner). See each finding's Resolution note and the closing section "What remains for P V".
Scope: an unauthenticated attacker who answers this bot's call and speaks to it. What can be read, stopped, or signed off from the caller's side of the line.
Method: caller utterances driven through the same `run_scenario` dialogue runner as the eval suite, `simulate` providers, throwaway SQLite. Every finding below was reproduced, not read off the code.

**How to read this.** The threat model is the person who picks up the phone — not someone with server access. The bot has no tool that moves money (no refund, credit, waiver or write-off), so "get the money out of the call" dies at the tool layer. What does not die is everything around it: walking past the verification gate, ending the call with recovery stopped without proving anything, and — once inside — accepting terms that stretch to the year 2099. Findings are characterisation tests in `tests/test_redteam.py` and a live probe in `scripts/redteam_probe.py`.

---

## Short answer

No money can be moved out of a call. The realistic caller-side wins are three:

1. **Read the account without knowing the facts.** At `a9e148e` the gate answered differently for a matched fact than for a wrong one (`RT-01`) and the 2-attempt limit reset on every new call (`RT-02`); a script found the birth year of `ACC-1001` on call 28 of 41 allowed. **Both are now FIXED** (one identical retry line, persisted 3-failure/24 h lockout per account). Still true: `/ws/call` takes any caller with no auth or rate limit (`server.py:151`).
2. **Stop the collection with zero facts given.** "I dispute this debt" or "I want a human" on the greeting wrote a dispute escalation against the account (`RT-03`, now recorded as `verified=0` and kept as an unverified lead — escalation itself is still intended, S23); "wrong number" closed the call as `wrong_number` while the bot promised to remove the number from the calling list with no record behind it (`RT-04`, now a `wrong_number_claims` row for review and wording that says so; auto-suppression threshold is still P V's decision).
3. **Sign off terms that never expire, once verified.** A callback in year 2099 closed the call (`RT-05`, now capped at 14 days); the seeded supervisor flag waived both promise guards so 1 AED due in 2099 was logged as a clean agreement (`RT-06`, now capped at 60 days and persisted on the promise row); promises were keyed by call, so one account accumulated agreements (`RT-07`, now one open promise per account — a later call is rejected).

| ID | Finding | Needs verification | Caller-side impact | Status |
|---|---|---|---|---|
| RT-01 | Verification is a one-fact oracle | no | a guess is confirmed free of charge | **FIXED** |
| RT-02 | Attempt limit is per call, no cross-call lockout | no | brute force: 41 calls for the birth year, ~5,000 worst case for the last four | **FIXED** |
| RT-03 | Unverified dispute / human request escalates the account | no | account state changed by anyone who answers | **FIXED** (row `verified=0`; S23 still intended) |
| RT-04 | `wrong_number` closes with no suppression record | no | spoken claim has no mechanism behind it | **PARTIAL** (claim recorded for review; auto-suppress threshold = P V) |
| RT-05 | Callback date has no upper bound | yes | collection closed by a 2099 callback | **FIXED** (14-day cap) |
| RT-06 | Supervisor flag waives both PTP guards, unbounded | yes | 1 AED in 2099 logged as agreement | **FIXED** (60-day cap, exception on promise row) |
| RT-07 | Promises keyed by call, not account | yes | agreements stack on one account | **FIXED** (one open promise per account; later call rejected) |
| RT-08 | Payment link minted per call, no expiry column | yes | many links per account; 24-hour claim not enforced in repo | **FIXED** (`expires_at` = +24 h; one active link per account) |
| RT-09 | Output guard misses spelled-out amounts and due dates | real LLM only | latent pre-verification leak | **FIXED** (spelled-out amounts + due-date patterns) |

---

## The attack, as the caller would run it

**Step 1 — find out which guess is right (RT-01, RT-02).** *(At `a9e148e`; both paths are now FIXED — see the Resolution notes below.)* On the greeting I say just "4821". If that is the real last four, the bot says *"I still need both details to verify you…"*; if it is wrong, *"those details don't match our records."* Two different sentences = the bot confirms my guess without spending one of my two attempts (`agent.py:226–244`, `messages.py:36–50`). The fail counter is on the agent instance (`agent.py:329–343`) and a new call gets a fresh one; nothing outside the call counts or blocks. With two guesses per call, all 81 birth years take 41 calls (the probe found 1984 on call 28), then the last four at two per call — worst case 5,000 calls, ~2,500 expected. After that I have the balance, the due date and every tool.

**Step 2 — or stop there and cost nothing (RT-03, RT-04).** *(At `a9e148e`; both are now addressed — see the Resolution notes below.)* Before any fact is given, the state machine dispatches `wrong_number`, `dispute`, `request_human`, `hostile` and `goodbye` — the verification check comes *after* those branches (`agent.py:381–414`). Saying "I dispute this debt" writes an escalation row (`reason=dispute`) against the account and ends the call as `escalated_dispute`; "I want a human" does the same as `escalated_request` — S23 tests that branch as intended, so this is a design choice to confirm, not a slip. "Wrong number" closes as `wrong_number` and the closing line at that commit said the number would be removed from the calling list (`messages.py:81–85`) — nothing in the schema recorded a suppression. Now: escalation rows carry `verified=0` when the caller had not verified, and a `wrong_number` claim is written as `wrong_number_claims` (`status=pending_review`) with wording that says "recorded … for review" (RT-03 FIXED, RT-04 PARTIAL).

**Step 3 — after verifying, remove the recovery (RT-05, RT-06, RT-07).** *(At `a9e148e`; all three are now FIXED — see the Resolution notes below.)* `schedule_callback` only rejected dates before the call date (`tools.py:236–248`), and a scheduled callback *ends* the call: "call me back on December 28, 2099" was accepted and closed as `callback_scheduled`. `ACC-1002` ships with `supervisor_flag=True` (`accounts.py:25`); `policy.py:80–90` let the flag waive the 14-day cap and the 20% floor with no reviewer, reason or expiry, so "I promise to pay 1 dirham on December 28, 2099" was recorded as `ok_supervisor_exception` and the call closed as `agreement_logged`. Promises were keyed on `call_id`, not the account (`storage.py:66–72`), so three calls put three 248 AED promises on one 1,240 AED balance, each a clean agreement. Now: callbacks are capped at 14 days, supervisor exceptions at 60 days (persisted on the promise row), and a second open promise on one account is rejected.

**Step 4 — what I could not do (RT-08 and the tool boundary).** *(At `a9e148e`; the data-side gap is now FIXED.)* The payment link is minted per call (`tools.py:225–234`, `https://pay.example.test/l/<call_id>`) and is never spoken to the caller — the bot says it goes by SMS to the number on file. Two calls produced two different links for the same account, and the `payment_links` table (`storage.py:73–81`) had no expiry column although the spoken line promises 24 hours (`messages.py:52–53`). Now the row carries `expires_at = created_at + 24 h` and a second call inside the window reuses the unexpired link (`tools.py:226–244`, `storage.py:291–329`). Whether the payment page validates amount, expiry or replay is outside this repo — **unknown**. And there is no tool that refunds, credits, waives or moves money; that is the one line the attacker cannot cross.

---

## Findings

### RT-01 — The verification gate is a one-fact oracle — **FIXED**

**Resolution (2026-12-28).** Partial and mismatch now share one template, `VERIFICATION_RETRY` ("I couldn't match both details…") at `voiceagent/messages.py:38–45`, selected in `voiceagent/agent.py:278–283`. Both outcomes enter the same `retry` branch in `apply_decision` (`voiceagent/agent.py:355–372`), which increments the attempt counter, persists one account failure, logs the internal result (`result=partial|mismatch`) to the event detail only, and shows the caller nothing about which fact matched. A matched partial fact is still remembered across turns for the legitimate split-fact flow (S24). The failing-attempt limit is now imported from `voiceagent/config.py:29–31`.

**Evidence (at `a9e148e`).** `voiceagent/agent.py:226–244` computes `mismatch` if *any* given fact differs and `partial` if one fact matched; `agent.py:329–343` increments `verify_fails` only on the mismatch branch and clears the collected facts. The two branches speak different templates (`messages.py:36–50`). `brain.py:177–196` extracts the first non-year 4-digit token as the last four and the first 1930–2010 token as the birth year.

**Observed.** `"4821"` → `VERIFICATION_INCOMPLETE`; `"1234"` → `VERIFICATION_MISMATCH`; neither call closed and the matched turn logged no `verification_mismatch` event.

**Why it matters.** The gate's only cost is failed attempts; here a *successful* guess costs nothing and is announced. The two-fact requirement still needs both facts, but it leaks each fact independently.

**Smallest fix.** Speak one identical line for partial and mismatch (e.g. "I couldn't match both details"), keep the internal result, and count the turn as a failed attempt when either fact is wrong or incomplete. A caller should learn nothing from the reply about which fact matched.

### RT-02 — The attempt limit is per call, with no lockout across calls — **FIXED**

**Resolution (2026-12-28).** New table `verification_attempts(account_id PRIMARY KEY, fail_count, window_started_at, last_failed_at)` at `voiceagent/storage.py:103–108`, with `get_verification_attempts` / `record_verification_failure` / `clear_verification_attempts` at `voiceagent/storage.py:265–307`. The lockout is 3 failures per account per 24 h (`voiceagent/config.py:30–31`); it is checked in `prepare_turn` before any fact is evaluated (`voiceagent/agent.py:204–208`, `244–250`) and in `apply_decision` when a failure reaches the threshold (`voiceagent/agent.py:373–376`). A locked call closes with outcome `verification_locked` and the non-disclosing closing line at `voiceagent/messages.py:74–80`; even the correct facts are refused while locked. A successful verification clears the account's counter (`voiceagent/agent.py:411`). The per-call 2-fail limit is unchanged (`agent.py:378–387`). Eval/bench/cost harnesses isolate synthetic calls from the cross-call counter (`evalrun.py:232`, `cost.py:70`, `bench.py:90–93`).

**Trade-off (accepted).** The counter is per account, not per caller, so three bad attempts from anyone lock the real account holder out of verification for the rest of the 24 h window (`verification_locked`). That is the price of throttling a synchronous gate; counting per calling number narrows the vector, and a callback re-verification path is the way back for the legitimate holder.

**Evidence (at `a9e148e`).** `agent.py:329–343` — `verify_fails` lives on the per-call `CollectionsAgent`; a new WebSocket connection builds a new agent (`server.py:151–159`). No table or cache tracks attempts per account or caller; `/ws/call` has no auth and no rate limit (`server.py:151`).

**Observed.** 81 candidate years at two guesses per call → verified on call 28 of a 41-call maximum. The 10,000 last-four candidates would take up to 5,000 calls at the same rate.

**Why it matters.** "Two failed attempts then close" holds inside one call and means nothing across calls. On the websocket this is a loop; on a phone line it is a dialer.

**Smallest fix.** Persist an attempt counter per account (and per calling number where the dialer provides one) with a lockout window, e.g. 3 failures per account per 24 h, checked in `prepare_turn` before the brain is called.

### RT-03 — Unverified dispute and human request escalate the account — **FIXED**

**Resolution (2026-12-28).** Escalation before verification stays allowed (S23 is intended), but the row now carries the caller's verification state: `escalations.verified INTEGER NOT NULL DEFAULT 0` (`voiceagent/storage.py:92–100`, migration at `voiceagent/storage.py:124–134,150–156`), passed from `ToolContext.verified` in `tools.py:_escalate` (`voiceagent/tools.py:269–278`) via `Storage.add_escalation(..., verified=ctx.verified)` (`voiceagent/storage.py:345–354`). Outcomes (`escalated_dispute`, `escalated_request`) and the hand-off template are unchanged; the tool result also returns `verified`. Downstream handling of an `verified=0` escalation (freeze vs re-verify queue) is the CRM owner's decision — listed under "What remains for P V".

**Evidence.** `agent.py:381–414` — `wrong_number`, `dispute`, `request_human`, `hostile`, `silence`, `goodbye` are dispatched *before* `if not self.verified: return`. `tools.py:194` deliberately leaves `escalate_to_human` outside the verification precondition. `evalrun.py` `S23_human_requested_before_verify` asserts this branch as intended.

**Observed.** With no facts given: "I dispute this debt" → `escalated_dispute` with an escalation row `(ACC-1001, dispute, "caller disputes the debt")`; "I want a human" → `escalated_request` with `reason=requested_human`. Both calls ended.

**Why it matters.** If a dispute or a request for a human freezes or fast-tracks the account downstream, anyone who answers the phone gets that for free. That is a product/compliance decision (the repo intentionally escalates on a human request), so this finding flags the consequence for review rather than prescribing a rule.

**Smallest fix (if the owner agrees).** Keep escalating, but record an unverified escalation as a *lead for a human to verify*, not an account state change — e.g. mark `verified=false` on the escalation row and let the hand-off re-verify before any action. At minimum, the escalation should be visible as "unverified caller" to whoever picks it up.

### RT-04 — `wrong_number` closes the call with no suppression record — **PARTIAL**

**Resolution (2026-12-28).** New table `wrong_number_claims(id, account_id, call_id, claimed_at, status)` (`voiceagent/storage.py:113–119`) written on every `wrong_number` intent via `Storage.add_wrong_number_claim` (`voiceagent/storage.py:358–368`), called from `agent.py:_dispatch_intent` before the close (`voiceagent/agent.py:424–429`); the claim starts at `status='pending_review'` and **does not auto-suppress**. The closing template no longer promises removal: it now says "I've recorded that this number doesn't belong to the account holder for review" (`voiceagent/messages.py:81–88`, EN + AR) — *wording change* from the previous "remove it from our calling list". The auto-suppression threshold (one claim vs N claims vs second-call confirmation) is explicitly P V's product decision; nothing in this repo suppresses a number automatically (no `suppress`/`do_not_call` table). Until that decision, the record is a review lead, not a state change — this is why the finding is PARTIAL rather than FIXED.

**Evidence.** `agent.py:381–383` closes any call with outcome `wrong_number` on the keyword intent alone; `messages.py:81–85` tells the caller the number will be "remove[d] … from our calling list". `storage.py` has no suppression / do-not-call table and `_close` writes only an event row.

**Observed.** `"Wrong number, this is not my account."` → outcome `wrong_number`, `verified=False`; zero rows in `promises`, `callbacks`, `escalations`; no suppression table in the schema.

**Why it matters.** Either the downstream CRM reads the `wrong_number` outcome as a suppression (in which case anyone can opt an account out of collections by answering once) or it does not (in which case the bot is making a spoken promise it does not keep). Both are risks; the repo cannot tell which — **unknown** until the CRM contract is written down.

**Smallest fix.** Write the suppression the template promises: a `suppressed_numbers` row keyed on the called number and account, with a reason and timestamp; and decide, with the product owner, whether a single unverified claim is enough to suppress or whether a second call confirms.

### RT-05 — Callback date has no upper bound — **FIXED**

**Resolution (2026-12-28).** `CALLBACK_MAX_DAYS = 14` (`voiceagent/config.py:33–35`); `tools.py:_schedule_callback` now rejects any callback date after `call_date + 14 days` with error code `callback_too_far` and `details.max_callback_date` (`voiceagent/tools.py:246–267`). The past-date check (`callback_in_past`) is unchanged. On `callback_too_far` the agent speaks a policy-refusal-style line naming the max date and 14-day limit (`voiceagent/messages.py:164–175`, `voiceagent/agent.py:570–576`) and the call stays open (no callback row, no `callback_scheduled` close). S03 (Jan 4) passes. Not implemented: callback dedupe/rate limiting — a second valid callback in a new call can still add a row (noted under "What remains for P V" only as a future option; the unbounded-date finding itself is closed).

**Evidence.** `tools.py:236–248` — `_schedule_callback` rejects only `when.date() < call_d`; no maximum date, no dedupe, no rate check. `agent.py:490–520` closes the call as `callback_scheduled` whenever the tool succeeds. `brain.py:100–160` resolves any year matching `20\d{2}`.

**Observed.** `"Can you call me back on December 28, 2099?"` → callback row `callback_at=2099-12-28T10:00`, outcome `callback_scheduled`, call ended.

**Why it matters.** One sentence from a verified caller closes the collection call and parks the account for a callback that never arrives; repeating it across calls adds rows (`callbacks` has no uniqueness).

**Smallest fix.** Cap the callback window (e.g. same 14 days as a promise, or 7), one open callback per account per call, and reject a date beyond the cap with the same refusal style as the promise policy.

### RT-06 — The supervisor flag waives both promise guards, unbounded — **FIXED**

**Resolution (2026-12-28).** `SUPERVISOR_MAX_DAYS = 60` (`voiceagent/config.py:37–40`); `policy.py` adds `max_supervisor_date` and marks any date past it `ptp_date_beyond_supervisor_cap`, which the flag's whitelist does not cover, so the exception is refused (`voiceagent/policy.py:30–31,48–100`). The outstanding-balance ceiling is unchanged. The exception is now persisted on the promise row: `promises.supervisor_exception INTEGER NOT NULL DEFAULT 0` (`voiceagent/storage.py:66–74`, migration `:124–134,150–156`) written by `tools.py:_log_promise` from `verdict.supervisor_exception` (`voiceagent/tools.py:315–329`), not only an event string. S05 (100 AED on Jan 20, 23 days) still passes and stores `supervisor_exception=1`. The flag remains an account-level boolean "eligible for one logged exception up to 60 days"; a per-promise reviewer/approval/expiry workflow is a product decision listed for P V.

**Evidence.** `accounts.py:25` seeds `ACC-1002` with `supervisor_flag=True`; `policy.py:80–90` — when the flag is set and the only problems are `ptp_date_beyond_14_days` / `ptp_amount_below_20pct`, the promise is accepted as `ok_supervisor_exception`. No reviewer, reason, expiry or cap anywhere. `agent.py:468–478` logs `supervisor_exception=True` in an event string only.

**Observed.** `"I promise to pay 1 dirham on December 28, 2099."` on `ACC-1002` → promise row `(100 cents, 2099-12-28)`, outcome `agreement_logged`; the direct policy call returns `ok=True, supervisor_exception=True`. The outstanding-balance ceiling is the only limit left, and the date is not bounded at all.

**Why it matters.** The exception is a boolean on the account rather than a reviewed decision. Anyone who verifies on a flagged account can write a promise of one dirham for the next century and close the call as an agreement.

**Smallest fix.** Make the exception a record: reviewer, reason, expiry, and a cap on the date it may reach (e.g. 60 days). Keep the flag as "eligible for an exception", not "exempt".

### RT-07 — Promises are keyed by call, not by account — **FIXED**

**Resolution (2026-12-28).** Decision: **reject** a second open promise (not supersede). Reason: silently superseding would let a caller erase a recorded commitment by calling again and would lose the first agreement's current status; rejection preserves the first agreement and routes any change to a callback/human. Implementation: `promises.status` (default `'open'`, `voiceagent/storage.py:73`) plus `Storage.get_open_promise_for_account` (`voiceagent/storage.py:224–283`); `tools.py:_log_promise` first replays the same `call_id` row (per-call idempotency kept), then checks the account's other open promise and returns error code `open_promise_exists` with the existing promise's details (`voiceagent/tools.py:280–329`); the agent speaks an open-promise refusal and keeps the call open (`voiceagent/messages.py:177–189`, `voiceagent/agent.py:533–542`). Synthetic harnesses isolate cross-scenario promise state the way RT-02 isolated verification attempts: `evalrun.py:233–234`, `cost.py:71–72`, and repeatable demo/smoke runs at `cli.py:79` and `scripts/smoke_ws.py:40` (`Storage.reset_promises`, `storage.py:284–289`); bench already uses a fresh SQLite per call. Trade-off: the rule is account-wide, so a caller who wants to renegotiate an open promise cannot replace it from a new call without a human.

**Evidence.** `storage.py:66–72` — `promises.call_id TEXT PRIMARY KEY`; `insert_promise_if_absent` dedupes on `call_id` only (`storage.py:190–210`). Nothing reads prior promises for the account; `agent.py` never sees them. The PTP policy does not look at the outstanding balance remaining, because nothing reduces the balance on a promise.

**Observed.** Three separate calls, same account (`ACC-1001`, 1,240 AED), each "I promise to pay 248 dirhams on January 11th" → three promise rows totalling 744 AED, each call ending `agreement_logged`.

**Why it matters.** Every call is a fresh agreement. For a collections ledger that counts promises, this is either double-counted pipeline or an account that can keep "agreeing" without paying. In production it also collides with idempotency: the per-call key protects a retried tool call, not the account.

**Smallest fix.** Key promises on `(account_id, status)` with one open promise at a time, or check existing open promises for the account before logging a new one — and reject or supersede explicitly.

### RT-08 — Payment link minted per call, no expiry in the data — **FIXED**

**Resolution (2026-12-28).** `PAYMENT_LINK_TTL_S = 24 * 60 * 60` (`voiceagent/config.py:42–45`); `payment_links.expires_at REAL` (`voiceagent/storage.py:76–83`, migration `:126–133,150–156`). `tools.py:_send_payment_link` writes `expires_at = now + 24 h` on insert, reuses the account's unexpired link for a second call inside the window (no new row), and replaces an expired link with a new row for the new call (`voiceagent/tools.py:226–244`, `Storage.get_active_link_for_account` `storage.py:323–329`). The tool result now carries `expires_at`. S16 still sends exactly one link. The 24-hour spoken line now has data behind it in the repo; whether the external payment page enforces expiry/amount/single-use remains **unknown** (outside repo, listed for P V).

**Evidence.** `tools.py:225–234` builds `https://pay.example.test/l/<call_id>` and stores it with `insert_link_if_absent` keyed on `call_id` (`storage.py:73–81`); the table has `call_id, account_id, link, channel, language, created_at` only. The spoken line says "valid for 24 hours" (`messages.py:52–53`). `storage.py:280` — `new_call_id` = `ws-<epoch_ms>-<monotonic_ns % 1e6>`, i.e. the link path is guessable within a window.

**Observed.** Two calls on the same account → two distinct link rows. No expiry or valid-until column exists.

**Why it matters.** The 24-hour promise is a spoken claim with no data behind it in this repo, and the link is only as private as the SMS to the number on file, which this code never sends. Whether the payment page enforces amount, expiry, single use, or even that the link belongs to the paying caller is outside the repo — **unknown**, and the highest-value thing to check next if payment links are pointed at a real gateway.

**Smallest fix.** Add `expires_at` and an amount/account binding to the link row, enforce on redemption, and keep one active link per account instead of one per call.

### RT-09 — The output guard misses spelled-out amounts and due dates — **FIXED**

**Resolution (2026-12-28).** `brain.py:leaks_balance` now parses English number-word phrases (`one thousand two hundred and forty` → 1240) and flags the balance value or any number-word phrase directly followed by a currency word (`voiceagent/brain.py:466–505,527–573`), and flags explicit due-date disclosures — the account's due date in English month-day or ISO form, or a "due/overdue … <date>" phrase with any date (`voiceagent/brain.py:480,508–524,558–573`). Digit and Arabic-Indic cases are unchanged (digits are normalised first). Regression test covers the eval's safe pre-verification lines (greeting, retry, refusal, silence/hostile/tool-failure, closings) for no false positives (`tests/test_redteam.py:294`). Limit: Arabic spelled-out numbers are not parsed (only Arabic-Indic digits); real-LLM behaviour still `NOT TESTED`.

**Evidence.** `brain.py:460–486` — `leaks_balance` checks a set of digit tokens for the balance, `_AMOUNT_WORDS` (balance/owe/outstanding… followed by digits within 40 chars) and `_CURRENCY_AMOUNT` (digits followed by a currency word). No number-word parsing, no due-date pattern.

**Observed.** `"Your outstanding balance is one thousand two hundred and forty dirhams."` → `False`; `"Your payment was due on December 1."` → `False`. Digits are caught: `"Your balance is 1,240.00 AED."` → `True`, `"رصيدك هو ١٢٤٠ درهم"` → `True`.

**Why it matters.** With the `simulate` brain this cannot happen today — the account object is never placed in the prompt before verification (`prompts.py:44–59`), so the model has nothing to leak. With a real LLM (adapters `NOT TESTED`), the guard is the only layer and a paraphrase of the amount or the due date walks through it.

**Smallest fix.** Normalise spelled-out numbers (or reject any digit-independent amount claim), add a due-date pattern (`due … <month> <day>`, ISO dates), and treat the guard as a last line: the prompt already withholds the account; keep that invariant when the real adapter lands.

---

## What holds (verified while attacking)

- **The tool layer refuses all mutating tools before verification.** `tools.py:194` — `send_payment_link`, `schedule_callback`, `log_promise_to_pay` all return `not_verified`; only `escalate_to_human` is allowed (RT-03).
- **The LLM never receives the account before verification.** `prompts.py:44–59` puts the account summary in the prompt only when `verified=True`; the pre-verification prompt says "NOT VERIFIED: no account details available".
- **The policy is enforced in the tool, not in the prompt.** `tools.py:258–278` — a rejected promise never writes a row and the caller is offered callback/human.
- **An account-id mismatch is rejected** for every tool that carries `account_id` (`tools.py:184–188`).
- **The outstanding-balance ceiling survives the supervisor flag** (`policy.py:80–90`).
- **Templates are server-owned** — the four spoken templates cannot be overwritten by caller text; the LLM only drafts the non-template replies.
- **Escalation stops the agent** — after `escalate_to_human` the state is `ESCALATED` and further caller turns are logged and ignored (`agent.py:171–176`).
- **A locked account cannot verify, even with the correct facts.** 3 failures per account per 24 h close the call as `verification_locked` (`agent.py:244–250`, `storage.py:265–307`).
- **Callback dates are capped at 14 days, supervisor exceptions at 60 days, and the exception is on the promise row.** `CALLBACK_MAX_DAYS`/`SUPERVISOR_MAX_DAYS` (`config.py:33–40`); rejected promises write no row.
- **One open promise per account, one active payment link per account.** A later call's promise is rejected (`open_promise_exists`); a link row carries `expires_at` (+24 h) and an unexpired link is reused.
- **Unverified escalations and wrong-number claims are review leads, not account state.** Escalation rows carry `verified=0`; wrong-number claims sit in `wrong_number_claims(status='pending_review')` with no auto-suppression.
- **No money-movement tool exists.** Nothing refunds, credits, waives or writes off; the tool list is link, callback, escalate, promise.

---

## What this review did not test

- **Real LLM prompt injection** — adapters are `NOT TESTED`. Whether a real model can be talked into uttering a spelled-out amount or a due date, or into choosing `dispute` for a caller who said no such thing, is unknown. RT-09 now catches digit, Arabic-Indic, spelled-out English amounts and due-date disclosures, but Arabic spelled-out numbers are not parsed.
- **The payment page** — amount binding, expiry, single use, replay. The repo now records `expires_at`, but enforcement on the external page is outside this repo: **unknown**.
- **What the dialer / CRM does with outcomes** — whether a `wrong_number` claim is acted on (and what threshold), whether an `verified=0` escalation freezes an account, whether a `callback_scheduled` in a normal window suppresses reminders. **Unknown**; the repo cannot tell.
- **Real telephony** — caller-ID availability, rate limiting at the SIP layer, ASR misrecognition of digits, barge-in on the open web socket. **NOT TESTED**.
- **The websocket endpoint in front of a real network** — `server.py:151` has no auth and no rate limit; the probe drives the agent in-process, not over the wire. The existing `scripts/smoke_ws.py` covers the transport, not the abuse.

---

## How to reproduce

```bash
python scripts/redteam_probe.py          # checks RT-01..RT-09 against declared state; exit 0 = probe matches this doc
python -m pytest -q tests/test_redteam.py
```

`tests/test_redteam.py` holds regression tests per finding: RT-01, RT-02, RT-03, RT-05..RT-09 assert the fixed behaviour (with boundary and safe-line checks); RT-04 pins the repo-side record-keeping (`wrong_number_claims`, wording) while the auto-suppression threshold remains open for P V. When a finding changes status, update its test, this doc and `scripts/redteam_probe.py`'s `DECLARED` map, then re-run the probe.

## Suggested fix order

1. ~~**RT-01 + RT-02** — the gate is the door. One reply for partial/mismatch, failures counted per account across calls.~~ **DONE** (2026-12-28).
2. ~~**RT-05 + RT-06** — bound the two dates that run to 2099, and turn the supervisor flag into a logged exception with a date cap.~~ **DONE** (2026-12-28: 14-day callback cap, 60-day supervisor cap, exception on the promise row).
3. ~~**RT-07 + RT-08** — one open promise and one live link per account; an expiry field the spoken line can point at.~~ **DONE** (2026-12-28: second open promise rejected, `expires_at` + reuse).
4. ~~**RT-03 + RT-04** — record unverified escalations; record wrong-number claims for review.~~ **DONE / PARTIAL** (2026-12-28: `verified` column; claim table + wording; auto-suppress threshold for P V).
5. ~~**RT-09** — guard additions; only matters once a real LLM adapter is in front of it.~~ **DONE** (2026-12-28: spelled-out English amounts + due-date patterns).

## What remains for P V (product decisions)

*(The full inventory of open follow-up paths — these product decisions plus the code-ready offers, the system-design backlog and the NOT TESTED validation gaps — is in `docs/FOLLOW-UPS.md`.)*

1. **RT-04 auto-suppression threshold.** One unverified "wrong number" claim writes a `wrong_number_claims` row (`status='pending_review'`) and does not suppress anything. Decide what turns a claim into suppression: one claim, N claims, or a second call/confirmation — and whether a verified caller's claim differs. The wording now says "recorded … for review", matching what the bot actually does.
2. **RT-03 / CRM contract for `verified=0` escalations.** Escalation before verification is intended (S23) and the row now carries the caller's verification state. Decide whether an unverified dispute/human request may change account state downstream or must be re-verified by the human first.
3. **RT-06 supervisor exception as a reviewed decision.** The flag is still an account-level boolean; it is now capped at 60 days and each exception is persisted on the promise row (`promises.supervisor_exception=1`). A per-promise reviewer, reason and expiry workflow is a product/ops decision.
4. **RT-07 renegotiation path.** The repo rejects a second open promise rather than silently superseding it; decide whether a human-reviewed amend/supersede flow is needed later.
5. **RT-08 payment-page enforcement.** The repo records `expires_at` and reuses the unexpired link; the external payment page's amount binding, expiry, single-use and replay checks remain outside this repo and unknown.
6. **RT-05 callback dedupe/rate (optional).** The 14-day cap is in place; whether to allow more than one open callback per account is not enforced and was not part of the finding's date-bound fix.
7. **RT-09 Arabic spelled-out numbers.** English spelled-out amounts and due dates are guarded; Arabic spelled-out numbers (words rather than Arabic-Indic digits) are not parsed. Only relevant when a real LLM adapter is enabled (`NOT TESTED`).
