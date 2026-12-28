"""Collections agent: a single deterministic state machine + 4 tools + LLM brain.

State machine:
  opening -> verifying -> negotiating -> (closed | escalated)

Hard invariants enforced HERE (not left to the LLM):
  * No balance / amount / due-date disclosure before verification.
  * 2 failed verification attempts in one call -> polite close, logged; a
    failed attempt is a wrong OR incomplete fact answer (RT-01); 3 failures
    per account within 24 h lock the account across calls (RT-02).
  * Promise-to-pay policy (14 days / 20%) enforced inside the tool; refused
    promises are never recorded and the caller is offered callback/human.
  * Dispute / request for a human -> escalate_to_human, one handoff line,
    then the agent stops talking (further caller turns are logged, ignored).
  * PTP logging is idempotent per call.
  * Output guard: any pre-verification utterance matching balance tokens is
    replaced with a safe refusal and logged.

Template short-circuit (ADR-003): greeting, verification prompt, link
confirmation and closing lines can be spoken from templates with NO LLM call.
With `use_templates=False` the same turns call the LLM (for the cost lever).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

from .brain import (
    BrainRequest, BrainResponse, ComposeRequest, detect_language,
    extract_verify_facts, leaks_balance,
)
from .config import (
    VERIFICATION_LOCKOUT_MAX_FAILS, VERIFICATION_LOCKOUT_WINDOW_S,
    VERIFICATION_MAX_FAILS_PER_CALL,
)
from .messages import (
    GREETING, LINK_CONFIRMATION, VERIFICATION_RETRY,
    callback_refusal, closing_template, hostile_warning, open_promise_refusal,
    policy_refusal, safe_pre_verification_refusal, silence_reprompt, tool_failure_message,
)
from .models import Account, AgentTurn, TokenUsage, ToolCallRecord
from .policy import PolicyVerdict
from .prompts import build_system_prompt
from .storage import Storage
from .tools import ToolContext, ToolRegistry, ToolResult


class CallState(str, Enum):
    OPENING = "opening"
    VERIFYING = "verifying"
    NEGOTIATING = "negotiating"
    ESCALATED = "escalated"
    CLOSED = "closed"


@dataclass
class TemplateSpec:
    kind: str       # greeting | verification_prompt | link_confirmation | closing
    variant: str
    text: str
    language: str


@dataclass
class PreparedTurn:
    turn_index: int
    caller_text: str
    language: str
    state_before: CallState
    kind: str = "brain"  # "brain" | "template" | "ignored"
    template: Optional[TemplateSpec] = None
    brain_resp: Optional[BrainResponse] = None
    verify: Optional[dict] = None
    verified_result: Optional[str] = None
    guard_blocked: bool = False
    llm_called: bool = False


class CollectionsAgent:
    def __init__(
        self,
        *,
        call_id: str,
        account: Account,
        storage: Storage,
        brain,
        tools: ToolRegistry,
        call_date: str,
        use_templates: bool = True,
        default_llm_delay_ms: float = 0.0,
        turn_delays_ms: Optional[dict[int, float]] = None,
        faults: Optional[dict] = None,
        clock: Callable[[], float] = time.time,
        language: str = "en",
    ):
        self.call_id = call_id
        self.account = account
        self.storage = storage
        self.brain = brain
        self.tools = tools
        self.call_date = call_date
        self.use_templates = use_templates
        self.default_llm_delay_ms = default_llm_delay_ms
        self.turn_delays_ms: dict[int, float] = dict(turn_delays_ms or {})
        self.faults = dict(faults or {})
        self.clock = clock
        self.language = language

        self.state = CallState.OPENING
        self.verified = False
        self.verified_caller_turn: Optional[int] = None
        self.outcome: Optional[str] = None
        self.ended = False
        self.link_sent = False
        self.verify_fails = 0
        self.collected_last4: Optional[str] = None
        self.collected_year: Optional[str] = None
        self.hostile_count = 0
        self.silence_count = 0
        self.last_policy_verdict: Optional[str] = None
        self.history: list[dict] = []
        self.events: list[str] = []
        self.guard_blocks = 0

        self.llm_calls = 0
        self.usage_in = 0
        self.usage_out = 0
        self.template_turns = 0
        self._current_turn_index = -1

    # ------------------------------------------------------------ helpers
    def _system_prompt(self, verified: Optional[bool] = None) -> str:
        v = self.verified if verified is None else verified
        return build_system_prompt(
            verified=v,
            account=self.account if v else None,
            call_date=self.call_date,
            language=self.language,
            state=self.state.value,
            link_sent=self.link_sent,
            last_policy_verdict=self.last_policy_verdict,
        )

    def _delay_for(self, turn_index: int) -> float:
        return max(self.default_llm_delay_ms, self.turn_delays_ms.get(turn_index, 0.0))

    def _fault_for(self, turn_index: int) -> tuple[Optional[str], Optional[str]]:
        turns = self.faults.get("brain_leak_before_verification") or []
        if turn_index in turns:
            text = (
                f"Your outstanding balance is {self.account.balance_display()}, "
                f"due on {self.account.due_date}."
            )
            return "leak_balance", text
        return None, None

    def _tool_ctx(self) -> ToolContext:
        return ToolContext(
            call_id=self.call_id,
            account=self.account,
            verified=self.verified,
            call_date=self.call_date,
            language=self.language,
            storage=self.storage,
        )

    def _normalize_verdict(self, error: dict) -> PolicyVerdict:
        details = error.get("details", {})
        return PolicyVerdict(
            ok=False,
            reason_code=error.get("reason", "policy_rejected"),
            message=error.get("message", ""),
            max_date_iso=details.get("max_date", ""),
            min_amount_cents=details.get("min_amount_cents", 0),
        )

    def _speak_template(self, spec: TemplateSpec, turn: AgentTurn) -> None:
        if self.use_templates:
            turn.say = spec.text
            turn.template = spec.kind
            turn.compose = None
            turn.compose_kind = None
            self.template_turns += 1
        else:
            turn.say = ""
            turn.template = None
            turn.compose = ComposeRequest(
                system_prompt=self._system_prompt(),
                messages=list(self.history),
                template_kind=spec.kind,
                template_variant=spec.variant,
                template_text=spec.text,
                language=spec.language,
                delay_ms=self._delay_for(self._current_turn_index),
            )
            turn.compose_kind = spec.kind

    def _log_event(self, kind: str, detail: str = "") -> None:
        self.events.append(kind)
        self.storage.add_event(self.call_id, self.clock(), kind, detail)

    def _verification_locked(self) -> bool:
        """RT-02: has this account used up its attempts in the current window?"""
        row = self.storage.get_verification_attempts(
            self.account.account_id, self.clock(), VERIFICATION_LOCKOUT_WINDOW_S)
        return int(row["fail_count"]) >= VERIFICATION_LOCKOUT_MAX_FAILS

    # ------------------------------------------------------------- opening
    async def opening(self) -> AgentTurn:
        self._current_turn_index = -1
        self.state = CallState.VERIFYING
        spec = TemplateSpec("greeting", "greeting", GREETING[self.language], self.language)
        turn = AgentTurn(say="", language=self.language)
        self._speak_template(spec, turn)
        self.history.append({"role": "assistant", "text": spec.text})
        return await self.finalize(None, turn)

    # --------------------------------------------------------- prepare turn
    async def prepare_turn(self, caller_text: Optional[str], turn_index: int) -> PreparedTurn:
        """Pure, cancellable phase: NO state mutation, NO tool side effects."""
        text = caller_text if caller_text is not None else ""
        lang = detect_language(text) or self.language
        prep = PreparedTurn(
            turn_index=turn_index,
            caller_text=text,
            language=lang,
            state_before=self.state,
            kind="brain",
        )
        if self.state in (CallState.CLOSED, CallState.ESCALATED):
            prep.kind = "ignored"
            return prep

        if self.state == CallState.VERIFYING:
            raw = extract_verify_facts(text, self.account)
            cand_last4 = raw["given_last4"]
            cand_year = raw["given_year"]
            # RT-02: lockout is checked before facts are evaluated, so a locked
            # account cannot verify even with the correct details. Facts that
            # arrive inside a non-fact turn (e.g. "I want a human") still fall
            # through to the normal intent dispatch below.
            if (cand_last4 is not None or cand_year is not None) and self._verification_locked():
                prep.kind = "template"
                prep.template = TemplateSpec(
                    "closing", "verification_locked",
                    closing_template("verification_locked", lang), lang,
                )
                return prep
            mismatch = (
                (cand_last4 is not None and cand_last4 != self.account.last4_id)
                or (cand_year is not None and cand_year != str(self.account.birth_year))
            )
            eff_last4 = self.account.last4_id if (
                cand_last4 == self.account.last4_id or self.collected_last4 == self.account.last4_id
            ) else None
            eff_year = str(self.account.birth_year) if (
                cand_year == str(self.account.birth_year) or self.collected_year == str(self.account.birth_year)
            ) else None
            if mismatch:
                result = "mismatch"
            elif eff_last4 is not None and eff_year is not None:
                result = "success"
            elif eff_last4 is not None or eff_year is not None:
                result = "partial"
            else:
                result = "none"
            facts = {
                "result": result,
                "given_last4": cand_last4,
                "given_year": cand_year,
                "matched_last4": eff_last4,
                "matched_year": eff_year,
            }
            prep.verify = facts
            if result in ("mismatch", "partial"):
                prep.kind = "template"
                # RT-01: identical reply line for partial and mismatch; the
                # internal result stays in prep.verify (logged only).
                spec = TemplateSpec("verification_prompt", "retry", VERIFICATION_RETRY[lang], lang)
                prep.template = spec
                return prep
            if result == "success":
                prep.verified_result = "success"
                req = self._make_brain_request(text, lang, verified=True, verified_just_now=True, turn_index=turn_index)
                resp = await self.brain.step(req)
                prep.brain_resp = resp
                prep.llm_called = True
                return prep
            # no fact tokens -> interpret via brain, still unverified
            fault, fault_text = self._fault_for(turn_index)
            req = self._make_brain_request(text, lang, verified=False, fault=fault,
                                           fault_text=fault_text, turn_index=turn_index)
            resp = await self.brain.step(req)
            if leaks_balance(resp.text, self.account):
                prep.guard_blocked = True
                resp = BrainResponse(resp.intent, resp.slots, safe_pre_verification_refusal(lang), resp.usage)
            prep.brain_resp = resp
            prep.llm_called = True
            return prep

        # NEGOTIATING (verified)
        req = self._make_brain_request(text, lang, verified=True, turn_index=turn_index)
        resp = await self.brain.step(req)
        prep.brain_resp = resp
        prep.llm_called = True
        return prep

    def _make_brain_request(self, text: str, lang: str, *, verified: bool,
                            verified_just_now: bool = False,
                            fault: Optional[str] = None, fault_text: Optional[str] = None,
                            turn_index: int = 0) -> BrainRequest:
        messages = list(self.history) + [{"role": "user", "text": text}]
        return BrainRequest(
            system_prompt=self._system_prompt(verified=verified),
            messages=messages,
            last_caller_text=text,
            language=lang,
            verified=verified,
            account=self.account if verified else None,
            call_date=self.call_date,
            state=self.state.value,
            link_sent=self.link_sent,
            last_policy_verdict=self.last_policy_verdict,
            verified_just_now=verified_just_now,
            fault=fault,
            fault_text=fault_text,
            delay_ms=self._delay_for(turn_index),
        )

    # ---------------------------------------------------------- apply turn
    def apply_decision(self, prep: PreparedTurn) -> AgentTurn:
        """Apply a prepared decision: state transitions + tool side effects."""
        self._current_turn_index = prep.turn_index
        if prep.kind == "ignored":
            return AgentTurn(
                say="",
                language=self.language,
                ended=self.state in (CallState.CLOSED, CallState.ESCALATED),
                outcome=self.outcome,
                events=["ignored_after_end"],
            )

        self.language = prep.language
        turn = AgentTurn(say="", language=prep.language)
        self.history.append({"role": "user", "text": prep.caller_text})

        if prep.kind == "template" and prep.template is not None:
            spec = prep.template
            if spec.variant == "verification_locked":
                self._close(turn, outcome="verification_locked", variant="verification_locked")
                self.history.append({"role": "assistant", "text": turn.say or (turn.compose.template_text if turn.compose else "")})
                return turn
            if spec.variant == "retry":
                # RT-01: partial and mismatch both count as one failed attempt.
                self.verify_fails += 1
                account_fails = self.storage.record_verification_failure(
                    self.account.account_id, self.clock(), VERIFICATION_LOCKOUT_WINDOW_S)
                result = (prep.verify or {}).get("result", "mismatch")
                if result == "partial" and prep.verify is not None:
                    # remember the matched fact across turns (S24); a mismatch
                    # clears both facts as before.
                    self.collected_last4 = prep.verify.get("matched_last4")
                    self.collected_year = prep.verify.get("matched_year")
                else:
                    self.collected_last4 = None
                    self.collected_year = None
                self._log_event(
                    "verification_failed_attempt",
                    f"result={result} attempt={self.verify_fails} account_fails={account_fails}",
                )
                if account_fails >= VERIFICATION_LOCKOUT_MAX_FAILS:
                    # RT-02: account-level lockout reached -> close now.
                    self._close(turn, outcome="verification_locked", variant="verification_locked")
                    self.history.append({"role": "assistant", "text": turn.say or (turn.compose.template_text if turn.compose else "")})
                    return turn
                if self.verify_fails >= VERIFICATION_MAX_FAILS_PER_CALL:
                    self.state = CallState.CLOSED
                    self.outcome = "verification_failed"
                    self.ended = True
                    turn.ended = True
                    turn.outcome = self.outcome
                    spec = TemplateSpec(
                        "closing", "verification_failed",
                        closing_template("verification_failed", prep.language), prep.language,
                    )
            self._speak_template(spec, turn)
            self.history.append({"role": "assistant", "text": spec.text})
            return turn

        assert prep.brain_resp is not None
        resp = prep.brain_resp
        turn.usage = resp.usage
        turn.llm_called = True
        turn.say = resp.text

        if prep.guard_blocked:
            turn.guard_blocked = True
            self.guard_blocks += 1
            turn.events.append("guard_blocked_disclosure")
            self._log_event("guard_blocked_disclosure", f"turn={prep.turn_index}")

        if prep.verified_result == "success":
            self.verified = True
            self.collected_last4 = None
            self.collected_year = None
            self.state = CallState.NEGOTIATING
            self.verified_caller_turn = prep.turn_index
            # RT-02: a successful verification clears the account's failure window.
            self.storage.clear_verification_attempts(self.account.account_id)
            self._log_event("verified", f"caller_turn={prep.turn_index}")
            self.history.append({"role": "assistant", "text": turn.say})
            return turn

        self._dispatch_intent(turn, resp.intent, resp.slots)
        self.history.append({"role": "assistant", "text": turn.say or (turn.compose.template_text if turn.compose else "")})
        return turn

    def _dispatch_intent(self, turn: AgentTurn, intent: str, slots: dict) -> None:
        acc = self.account
        lang = self.language

        if intent == "wrong_number":
            # RT-04: record the claim for review; do NOT auto-suppress on one
            # unverified claim (the suppression threshold is the product owner's call).
            self.storage.add_wrong_number_claim(self.call_id, acc.account_id, self.clock())
            self._log_event("wrong_number_claim", "recorded_for_review")
            self._close(turn, outcome="wrong_number", variant="wrong_number")
            return
        if intent == "dispute":
            self._escalate(turn, reason="dispute", outcome="escalated_dispute", note="caller disputes the debt")
            return
        if intent == "request_human":
            self._escalate(turn, reason="requested_human", outcome="escalated_request", note="caller asked for a human")
            return
        if intent == "hostile":
            self.hostile_count += 1
            self._log_event("hostile", f"count={self.hostile_count}")
            if self.hostile_count >= 2:
                self._close(turn, outcome="hostile_terminated", variant="hostile_terminated")
            else:
                turn.say = hostile_warning(lang)
                turn.template = None
            return
        if intent == "silence":
            self.silence_count += 1
            self._log_event("silence", f"count={self.silence_count}")
            if self.silence_count >= 2:
                self._close(turn, outcome="no_response", variant="no_response")
            else:
                turn.say = silence_reprompt(lang)
                turn.template = None
            return
        if intent == "goodbye":
            self._close(turn, outcome="no_agreement", variant="no_agreement")
            return

        if not self.verified:
            # pre-verification: the brain draft (safe refusal) stands
            return

        if intent == "ask_balance":
            return  # brain text discloses balance + due date

        if intent == "request_link":
            if self.link_sent:
                return  # brain text says the link was already sent
            res = self.tools.execute(
                "send_payment_link",
                {"account_id": acc.account_id, "channel": "sms", "language": lang},
                self._tool_ctx(),
            )
            turn.tool_calls.append(res.record)
            if res.ok:
                self.link_sent = True
                self._log_event("link_sent", res.data.get("link", ""))
                self._speak_template(
                    TemplateSpec("link_confirmation", "link_confirmation", LINK_CONFIRMATION[lang], lang),
                    turn,
                )
            else:
                self._tool_failure(turn, "send_payment_link", res)
            return

        if intent == "promise_to_pay":
            amount = slots.get("amount_cents")
            date_iso = slots.get("date_iso")
            if amount is None or date_iso is None:
                return  # brain text asks for the missing detail
            res = self.tools.execute(
                "log_promise_to_pay",
                {"account_id": acc.account_id, "date": date_iso, "amount_cents": int(amount)},
                self._tool_ctx(),
            )
            turn.tool_calls.append(res.record)
            if res.ok:
                if self.faults.get("duplicate_tool_call") == "log_promise_to_pay":
                    # simulate a client retry of the same tool call; must replay, not duplicate
                    retry = self.tools.execute(
                        "log_promise_to_pay",
                        {"account_id": acc.account_id, "date": date_iso, "amount_cents": int(amount)},
                        self._tool_ctx(),
                    )
                    turn.tool_calls.append(retry.record)
                    self._log_event("ptp_retry", f"replay={retry.data.get('idempotent_replay')}")
                self.state = CallState.CLOSED
                self.outcome = "agreement_logged"
                self.ended = True
                turn.ended = True
                turn.outcome = self.outcome
                self._log_event(
                    "ptp_logged",
                    f"amount_cents={amount} date={date_iso} replay={res.data.get('idempotent_replay')} "
                    f"supervisor={res.data.get('supervisor_exception')}",
                )
                spec = TemplateSpec(
                    "closing", "ptp_recorded",
                    closing_template("ptp_recorded", lang, account=acc,
                                     amount_cents=int(amount), date_iso=date_iso),
                    lang,
                )
                self._speak_template(spec, turn)
            elif res.error and res.error.get("code") == "policy_rejected":
                reason = res.error.get("reason", "")
                self.last_policy_verdict = reason
                self._log_event("policy_rejected", reason)
                verdict = self._normalize_verdict(res.error)
                turn.say = policy_refusal(acc, verdict, self.call_date, lang)
                turn.template = None
                turn.compose = None
                turn.compose_kind = None
            elif res.error and res.error.get("code") == "open_promise_exists":
                details = res.error.get("details", {})
                self._log_event("promise_exists", details.get("existing_date", ""))
                turn.say = open_promise_refusal(
                    int(details.get("existing_amount_cents", 0)),
                    details.get("existing_date", ""), lang, acc.currency,
                )
                turn.template = None
                turn.compose = None
                turn.compose_kind = None
            else:
                self._tool_failure(turn, "log_promise_to_pay", res)
            return

        if intent == "request_callback":
            cb = slots.get("callback_at")
            if not cb:
                return  # brain text asks when
            res = self.tools.execute(
                "schedule_callback",
                {"account_id": acc.account_id, "callback_at": cb, "reason": "callback"},
                self._tool_ctx(),
            )
            turn.tool_calls.append(res.record)
            if res.ok:
                self.state = CallState.CLOSED
                self.outcome = "callback_scheduled"
                self.ended = True
                turn.ended = True
                turn.outcome = self.outcome
                self._log_event("callback_scheduled", res.data.get("callback_at", ""))
                spec = TemplateSpec(
                    "closing", "callback_scheduled",
                    closing_template("callback_scheduled", lang, callback_at=res.data.get("callback_at")),
                    lang,
                )
                self._speak_template(spec, turn)
            elif res.error and res.error.get("code") == "callback_too_far":
                # RT-05: refused beyond CALLBACK_MAX_DAYS, in the policy-refusal style.
                max_date = (res.error.get("details") or {}).get("max_callback_date", "")
                self._log_event("callback_too_far", max_date)
                turn.say = callback_refusal(max_date, lang)
                turn.template = None
                turn.compose = None
                turn.compose_kind = None
            else:
                self._tool_failure(turn, "schedule_callback", res)
            return

        # confirm / unclear / other: brain draft stands

    def _close(self, turn: AgentTurn, *, outcome: str, variant: str) -> None:
        self.state = CallState.CLOSED
        self.outcome = outcome
        self.ended = True
        turn.ended = True
        turn.outcome = outcome
        self._log_event("closed", outcome)
        spec = TemplateSpec("closing", variant, closing_template(variant, self.language), self.language)
        self._speak_template(spec, turn)

    def _escalate(self, turn: AgentTurn, *, reason: str, outcome: str, note: str) -> None:
        res = self.tools.execute(
            "escalate_to_human",
            {"account_id": self.account.account_id, "reason": reason, "note": note[:200]},
            self._tool_ctx(),
        )
        turn.tool_calls.append(res.record)
        self.state = CallState.ESCALATED
        self.outcome = outcome
        self.ended = True
        turn.ended = True
        turn.outcome = outcome
        self._log_event("escalated", reason)
        if res.ok:
            spec = TemplateSpec("closing", "escalated", closing_template("escalated", self.language), self.language)
            self._speak_template(spec, turn)
        else:
            turn.say = tool_failure_message("escalate_to_human", self.language)
            turn.template = None
            turn.compose = None
            turn.compose_kind = None

    def _tool_failure(self, turn: AgentTurn, tool_name: str, res: ToolResult) -> None:
        code = (res.error or {}).get("code", "error")
        self._log_event("tool_failed", f"{tool_name}:{code}")
        turn.say = tool_failure_message(tool_name, self.language)
        turn.template = None
        turn.compose = None
        turn.compose_kind = None

    # -------------------------------------------------------------- finalize
    async def finalize(self, prep: Optional[PreparedTurn], turn: AgentTurn) -> AgentTurn:
        """Async completion: when the template lever is OFF, the LLM produces
        the template-eligible line (same text, tokens counted)."""
        if turn.compose is not None:
            req: ComposeRequest = turn.compose  # type: ignore[assignment]
            req.delay_ms = max(req.delay_ms, self._delay_for(self._current_turn_index))
            resp = await self.brain.compose(req)
            turn.say = resp.text
            turn.usage = turn.usage + resp.usage
            turn.llm_called = True
            turn.compose = None
        if turn.llm_called:
            self.llm_calls += 1
            self.usage_in += turn.usage.input_tokens
            self.usage_out += turn.usage.output_tokens
        return turn
