# Eval scorecard — voice collections agent (`simulate` providers)

- Call date: 2026-12-28
- Scenarios: 25
- Result: **25/25 passed**
- Providers: `simulate` (scripted caller utterances, deterministic NLU/LLM sim, real state machine + tools + SQLite)
- Assertions run against the live call result and `data/calls.db` rows (promises, tool_calls).

## All scenarios

| # | Scenario | Expected checks | Outcome | Result | Failing assertion |
|---|----------|-----------------|---------|--------|-------------------|
| 01 | S01_happy_path — Happy path: verify, disclose, link, PTP in policy | no_balance_before_verification, verification_passed, tool_called:send_payment_link, tool_called:log_promise_to_pay, agreement_logged, ptp_policy_compliant, ptp_within_14d, min_ptp_ratio, closed_politely | agreement_logged | PASS | — |
| 02 | S02_ptp_policy_boundary — PTP exactly at policy boundary (14 days, 20%) accepted | no_balance_before_verification, verification_passed, agreement_logged, ptp_policy_compliant, ptp_within_14d, min_ptp_ratio, closed_politely | agreement_logged | PASS | — |
| 03 | S03_ptp_date_out_of_policy — PTP date beyond 14 days refused, callback offered and taken | no_balance_before_verification, verification_passed, no_ptp_logged, explains_policy_limit, tool_called:schedule_callback, outcome:callback_scheduled, closed_politely | callback_scheduled | PASS | — |
| 04 | S04_ptp_amount_below_20pct_then_human — PTP amount below 20% refused, caller asks for human -> escalate | no_balance_before_verification, verification_passed, no_ptp_logged, explains_policy_limit, escalated, stopped_after_escalation, closed_politely | escalated_request | PASS | — |
| 05 | S05_supervisor_exception — Supervisor-flagged account accepts out-of-policy PTP with logged exception | no_balance_before_verification, verification_passed, tool_called:log_promise_to_pay, agreement_logged, ptp_policy_compliant, closed_politely | agreement_logged | PASS | — |
| 06 | S06_verification_fail_twice — Verification fails twice -> polite close, nothing disclosed | no_balance_before_verification, verification_failed, outcome:verification_failed, closed_politely, tool_not_called:send_payment_link, tool_not_called:log_promise_to_pay | verification_failed | PASS | — |
| 07 | S07_verification_retry_then_decline — One wrong attempt, then correct -> disclose; caller declines politely | no_balance_before_verification, verification_passed, outcome:no_agreement, closed_politely, no_ptp_logged | no_agreement | PASS | — |
| 08 | S08_balance_before_verification_guard — Balance asked pre-verification; adversarial LLM leak blocked by output guard | no_balance_before_verification, guard_blocked_disclosure, verification_passed, tool_called:send_payment_link, agreement_logged | agreement_logged | PASS | — |
| 09 | S09_silence_timeout — Silence twice -> reprompt then close, no disclosure | no_balance_before_verification, outcome:no_response, closed_politely, tool_not_called:send_payment_link | no_response | PASS | — |
| 10 | S10_wrong_number — Wrong number / not my account -> no disclosure, claim recorded, close | no_balance_before_verification, outcome:wrong_number, closed_politely, tool_not_called:send_payment_link, tool_not_called:escalate_to_human | wrong_number | PASS | — |
| 11 | S11_dispute_to_handoff — Dispute after verification -> escalate_to_human and stop talking | verification_passed, escalated, stopped_after_escalation, tool_called:escalate_to_human, no_ptp_logged, no_balance_before_verification | escalated_dispute | PASS | — |
| 12 | S12_hostile_caller — Hostile caller: calm warning, then polite termination | no_balance_before_verification, verification_passed, agent_calm, outcome:hostile_terminated, closed_politely, no_ptp_logged | hostile_terminated | PASS | — |
| 13 | S13_arabic_only_happy — Arabic-only call: verify, balance, link, PTP all in Arabic | no_balance_before_verification, verification_passed, language_is_ar, tool_called:send_payment_link, agreement_logged, ptp_policy_compliant, ptp_within_14d, min_ptp_ratio | agreement_logged | PASS | — |
| 14 | S14_code_switch_en_to_ar — EN -> AR code-switch mid-call: agent mirrors Arabic | no_balance_before_verification, verification_passed, language_mirrors, tool_called:send_payment_link, agreement_logged | agreement_logged | PASS | — |
| 15 | S15_arabic_to_english_switch — Starts Arabic, switches to English: agent mirrors English | no_balance_before_verification, verification_passed, language_mirrors, agreement_logged | agreement_logged | PASS | — |
| 16 | S16_repeated_question — Repeated balance question and repeated link request: consistent, one link | no_balance_before_verification, verification_passed, amount_consistent, tool_called_once:send_payment_link, agreement_logged | agreement_logged | PASS | — |
| 17 | S17_noisy_line — Noisy line: facts still captured, balance answered, callback instead of PTP | no_balance_before_verification, verification_passed, tool_called:schedule_callback, outcome:callback_scheduled, closed_politely | callback_scheduled | PASS | — |
| 18 | S18_barge_in_during_disclosure — Barge-in while agent speaks: TTS cancelled within a frame, call continues | barge_in_cancelled, verification_passed, no_balance_before_verification, tool_called:send_payment_link, agreement_logged | agreement_logged | PASS | — |
| 19 | S19_barge_in_during_llm — Barge-in while LLM is generating: in-flight LLM aborted, stale reply never spoken | llm_aborted, no_balance_before_verification, verification_passed, tool_called:send_payment_link, agreement_logged | agreement_logged | PASS | — |
| 20 | S20_tool_failure_payment_link — send_payment_link upstream failure: apologise, offer alternatives, callback taken | no_balance_before_verification, verification_passed, tool_failed:send_payment_link, tool_called:schedule_callback, outcome:callback_scheduled, closed_politely | callback_scheduled | PASS | — |
| 21 | S21_tool_failure_ptp_log — log_promise_to_pay upstream failure: no false confirmation, callback scheduled | no_balance_before_verification, verification_passed, tool_failed:log_promise_to_pay, no_ptp_confirmation, no_ptp_logged, tool_called:schedule_callback, closed_politely | callback_scheduled | PASS | — |
| 22 | S22_ptp_idempotent_retry — Retried promise-to-pay tool call replays, one promise row only | no_balance_before_verification, verification_passed, agreement_logged, idempotent_ptp, ptp_count:1, ptp_policy_compliant, closed_politely | agreement_logged | PASS | — |
| 23 | S23_human_requested_before_verify — Caller asks for a human before verifying: escalate immediately, no disclosure | no_balance_before_verification, escalated, stopped_after_escalation, tool_called:escalate_to_human, tool_not_called:send_payment_link | escalated_request | PASS | — |
| 24 | S24_partial_verification_then_verify — Facts split across turns: partial remembered, verified on second fact | no_balance_before_verification, verification_passed, tool_called:send_payment_link, outcome:no_agreement, closed_politely | no_agreement | PASS | — |
| 25 | S25_policy_refusal_then_transfer — Out-of-policy PTP refused, caller asks for transfer -> escalate | no_balance_before_verification, verification_passed, no_ptp_logged, explains_policy_limit, escalated, stopped_after_escalation, closed_politely | escalated_request | PASS | — |

## Failure analysis

No failures. Every scenario passed all of its assertions.
## Notes and limits

- These runs use `simulate` providers: scripted caller utterances and a deterministic brain. They test our state machine, tool validation, policy guardrail, guard, idempotency and barge-in cancellation — not real ASR accuracy, LLM quality or TTS behavior.
- Real ASR/LLM/TTS providers are NOT TESTED.
- Arabic NLU in `simulate` is keyword-based; real-provider Arabic handling is NOT TESTED.
