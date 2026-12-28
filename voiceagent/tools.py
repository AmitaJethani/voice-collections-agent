"""The agent's 4 tools: validated JSON-schema args, explicit error codes,
every call logged with timestamps in SQLite.

Tools:
  - send_payment_link    (requires verified)
  - schedule_callback    (requires verified)
  - escalate_to_human    (always allowed; ends the agent's turn)
  - log_promise_to_pay   (requires verified; policy-guarded; idempotent per call)
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional

from . import policy
from .config import CALLBACK_MAX_DAYS, PAYMENT_LINK_TTL_S
from .models import Account, ToolCallRecord
from .storage import Storage

TOOL_SCHEMAS: dict[str, dict] = {
    "send_payment_link": {
        "description": "Send a secure payment link to the verified caller by SMS or WhatsApp. Idempotent per call.",
        "parameters": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string", "pattern": r"^ACC-\d{4}$"},
                "channel": {"type": "string", "enum": ["sms", "whatsapp"]},
                "language": {"type": "string", "enum": ["en", "ar"]},
            },
            "required": ["account_id"],
            "additionalProperties": False,
        },
    },
    "schedule_callback": {
        "description": "Schedule a callback to the caller at a specific local date-time.",
        "parameters": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string", "pattern": r"^ACC-\d{4}$"},
                "callback_at": {"type": "string", "format": "date-time"},
                "reason": {"type": "string", "enum": ["callback", "policy_exception_review", "customer_request"]},
            },
            "required": ["account_id", "callback_at"],
            "additionalProperties": False,
        },
    },
    "escalate_to_human": {
        "description": "Transfer the caller to a human colleague (dispute, request for a human, hostile caller). Ends agent speech.",
        "parameters": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string", "pattern": r"^ACC-\d{4}$"},
                "reason": {"type": "string", "enum": ["dispute", "requested_human", "requested_review", "hostile_caller", "other"]},
                "note": {"type": "string", "maxLength": 200},
            },
            "required": ["reason"],
            "additionalProperties": False,
        },
    },
    "log_promise_to_pay": {
        "description": "Record the caller's promise to pay a specific amount by a date. Enforces the 14-day / 20% policy; idempotent per call.",
        "parameters": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string", "pattern": r"^ACC-\d{4}$"},
                "date": {"type": "string", "format": "date"},
                "amount_cents": {"type": "integer", "minimum": 1},
            },
            "required": ["account_id", "date", "amount_cents"],
            "additionalProperties": False,
        },
    },
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class SchemaError(Exception):
    def __init__(self, field: str, message: str):
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


def validate_args(schema: dict, args: Any) -> None:
    """Minimal JSON-Schema subset validator for our 4 tool schemas."""
    if not isinstance(args, dict):
        raise SchemaError("$", "arguments must be an object")
    params = schema["parameters"]
    props = params.get("properties", {})
    for req in params.get("required", []):
        if req not in args:
            raise SchemaError(req, "is required")
    if params.get("additionalProperties") is False:
        extra = set(args) - set(props)
        if extra:
            raise SchemaError(sorted(extra)[0], "is not an allowed property")
    for key, value in args.items():
        spec = props[key]
        typ = spec.get("type")
        if typ == "string":
            if not isinstance(value, str):
                raise SchemaError(key, "must be a string")
        elif typ == "integer":
            if not isinstance(value, int) or isinstance(value, bool):
                raise SchemaError(key, "must be an integer")
        else:
            continue
        if "enum" in spec and value not in spec["enum"]:
            raise SchemaError(key, f"must be one of {spec['enum']}")
        if "pattern" in spec and isinstance(value, str) and not re.search(spec["pattern"], value):
            raise SchemaError(key, f"does not match pattern {spec['pattern']}")
        if "minimum" in spec and isinstance(value, int) and value < spec["minimum"]:
            raise SchemaError(key, f"must be >= {spec['minimum']}")
        if "maxLength" in spec and isinstance(value, str) and len(value) > spec["maxLength"]:
            raise SchemaError(key, f"must be <= {spec['maxLength']} chars")
        fmt = spec.get("format")
        if fmt == "date" and isinstance(value, str):
            if not _DATE_RE.match(value):
                raise SchemaError(key, "must be YYYY-MM-DD")
            try:
                date.fromisoformat(value)
            except ValueError:
                raise SchemaError(key, "is not a valid calendar date")
        if fmt == "date-time" and isinstance(value, str):
            try:
                datetime.fromisoformat(value)
            except ValueError:
                raise SchemaError(key, "must be ISO-8601 date-time (YYYY-MM-DDTHH:MM)")


@dataclass
class ToolContext:
    call_id: str
    account: Account
    verified: bool
    call_date: str
    language: str
    storage: Storage
    clock: Callable[[], float] = time.time


@dataclass
class ToolResult:
    ok: bool
    data: dict = field(default_factory=dict)
    error: Optional[dict] = None
    latency_ms: float = 0.0
    record: Optional[ToolCallRecord] = None


class ToolRegistry:
    def __init__(self, storage: Storage, faults: Optional[dict[str, str]] = None):
        self.storage = storage
        self.faults: dict[str, str] = dict(faults or {})
        self._seq = 0

    def _log(self, ctx: ToolContext, name: str, args: dict, ok: bool, result: Any,
             error_code: Optional[str], latency_ms: float) -> ToolCallRecord:
        self._seq += 1
        rec = ToolCallRecord(
            seq=self._seq,
            ts=ctx.clock(),
            name=name,
            args=args,
            ok=ok,
            result=result,
            error_code=error_code,
            latency_ms=latency_ms,
        )
        ctx.storage.add_tool_call(ctx.call_id, rec)
        return rec

    def execute(self, name: str, args: dict, ctx: ToolContext) -> ToolResult:
        t0 = time.perf_counter()
        if name not in TOOL_SCHEMAS:
            return self._finish(ctx, name, args if isinstance(args, dict) else {}, t0, False, {},
                                {"code": "unknown_tool", "message": f"no such tool: {name}"})
        # 1. schema validation
        try:
            validate_args(TOOL_SCHEMAS[name], args)
        except SchemaError as e:
            return self._finish(ctx, name, args if isinstance(args, dict) else {}, t0, False, {},
                                {"code": "validation_error", "field": e.field, "message": e.message})
        # 2. account match
        if "account_id" in args and args["account_id"] != ctx.account.account_id:
            return self._finish(ctx, name, args, t0, False, {},
                                {"code": "account_mismatch", "field": "account_id",
                                 "message": "account_id does not match the call's account"})
        # 3. precondition: verification
        if name in ("send_payment_link", "schedule_callback", "log_promise_to_pay") and not ctx.verified:
            return self._finish(ctx, name, args, t0, False, {},
                                {"code": "not_verified", "message": "caller must be verified before this tool can run"})
        # 4. injected upstream failure (simulate fault for tests/evals)
        if name in self.faults:
            code = self.faults[name]
            return self._finish(ctx, name, args, t0, False, {},
                                {"code": code, "message": f"simulated upstream failure: {code}"})
        # 5. tool body
        try:
            if name == "send_payment_link":
                return self._send_payment_link(ctx, args, t0)
            if name == "schedule_callback":
                return self._schedule_callback(ctx, args, t0)
            if name == "escalate_to_human":
                return self._escalate(ctx, args, t0)
            if name == "log_promise_to_pay":
                return self._log_promise(ctx, args, t0)
        except Exception as e:  # pragma: no cover - defensive
            return self._finish(ctx, name, args, t0, False, {},
                                {"code": "internal_error", "message": str(e)})
        return self._finish(ctx, name, args, t0, False, {}, {"code": "unknown_tool", "message": name})

    def _finish(self, ctx: ToolContext, name: str, args: dict, t0: float, ok: bool,
                data: dict, error: Optional[dict]) -> ToolResult:
        latency_ms = (time.perf_counter() - t0) * 1000.0
        rec = self._log(ctx, name, args, ok, data if ok else {"error": error},
                        None if ok else (error or {}).get("code"), latency_ms)
        return ToolResult(ok=ok, data=data, error=error, latency_ms=latency_ms, record=rec)

    # -- tool bodies ------------------------------------------------------
    def _send_payment_link(self, ctx: ToolContext, args: dict, t0: float) -> ToolResult:
        channel = args.get("channel", "sms")
        language = args.get("language", ctx.language)
        now = ctx.clock()
        # 1. retried tool call for this call replays the same row
        row = ctx.storage.get_link_for_call(ctx.call_id)
        created = False
        if row is None:
            # 2. RT-08: one active link per account — reuse an unexpired one
            row = ctx.storage.get_active_link_for_account(ctx.account.account_id, now)
        if row is None:
            link = f"https://pay.example.test/l/{ctx.call_id}"
            row, created = ctx.storage.insert_link_if_absent(
                ctx.call_id, ctx.account.account_id, link, channel, language, now,
                expires_at=now + PAYMENT_LINK_TTL_S,
            )
        data = {"link": row["link"], "channel": row["channel"], "language": row["language"],
                "already_sent": not created, "expires_at": row.get("expires_at")}
        return self._finish(ctx, "send_payment_link", args, t0, True, data, None)

    def _schedule_callback(self, ctx: ToolContext, args: dict, t0: float) -> ToolResult:
        callback_at = args["callback_at"]
        when = datetime.fromisoformat(callback_at)
        call_d = date.fromisoformat(ctx.call_date)
        if when.date() < call_d:
            return self._finish(ctx, "schedule_callback", args, t0, False, {},
                                {"code": "callback_in_past", "field": "callback_at",
                                 "message": "callback must be on or after the call date"})
        max_cb = call_d + timedelta(days=CALLBACK_MAX_DAYS)
        if when.date() > max_cb:
            return self._finish(
                ctx, "schedule_callback", args, t0, False, {},
                {"code": "callback_too_far", "field": "callback_at",
                 "message": f"callback must be on or before {max_cb.isoformat()} "
                            f"({CALLBACK_MAX_DAYS} days from the call date)",
                 "details": {"max_callback_date": max_cb.isoformat()}},
            )
        reason = args.get("reason", "callback")
        cb_id = ctx.storage.add_callback(ctx.call_id, ctx.account.account_id,
                                         when.strftime("%Y-%m-%dT%H:%M"), reason, ctx.clock())
        data = {"callback_id": cb_id, "callback_at": when.strftime("%Y-%m-%dT%H:%M"), "reason": reason}
        return self._finish(ctx, "schedule_callback", args, t0, True, data, None)

    def _escalate(self, ctx: ToolContext, args: dict, t0: float) -> ToolResult:
        account_id = args.get("account_id", ctx.account.account_id)
        reason = args["reason"]
        note = args.get("note", "")
        # RT-03: record whether the caller was verified when the escalation was raised.
        esc_id = ctx.storage.add_escalation(ctx.call_id, account_id, reason, note, ctx.clock(),
                                            verified=ctx.verified)
        data = {"escalation_id": esc_id, "reason": reason, "account_id": account_id,
                "verified": ctx.verified}
        return self._finish(ctx, "escalate_to_human", args, t0, True, data, None)

    def _log_promise(self, ctx: ToolContext, args: dict, t0: float) -> ToolResult:
        # 1. Per-call idempotency (RT-07): a retried tool call replays the row.
        existing = ctx.storage.get_promise(ctx.call_id)
        if existing is not None:
            data = {
                "promise": existing,
                "idempotent_replay": True,
                "supervisor_exception": bool(existing.get("supervisor_exception")),
            }
            return self._finish(ctx, "log_promise_to_pay", args, t0, True, data, None)
        verdict = policy.check_ptp_policy(
            ctx.account, args["amount_cents"], args["date"], ctx.call_date
        )
        if not verdict.ok:
            return self._finish(
                ctx, "log_promise_to_pay", args, t0, False, {},
                {
                    "code": "policy_rejected",
                    "reason": verdict.reason_code,
                    "message": verdict.message,
                    "details": {
                        "max_date": verdict.max_date_iso,
                        "min_amount_cents": verdict.min_amount_cents,
                    },
                },
            )
        # 2. RT-07: one open promise per account — reject a second call's promise.
        open_promise = ctx.storage.get_open_promise_for_account(
            ctx.account.account_id, exclude_call_id=ctx.call_id
        )
        if open_promise is not None:
            return self._finish(
                ctx, "log_promise_to_pay", args, t0, False, {},
                {"code": "open_promise_exists",
                 "message": "account already has an open promise-to-pay; one open promise per account",
                 "details": {
                     "existing_call_id": open_promise["call_id"],
                     "existing_date": open_promise["date_iso"],
                     "existing_amount_cents": open_promise["amount_cents"],
                 }},
            )
        row, created = ctx.storage.insert_promise_if_absent(
            ctx.call_id, ctx.account.account_id, args["date"], args["amount_cents"], ctx.clock(),
            supervisor_exception=verdict.supervisor_exception,
        )
        data = {
            "promise": row,
            "idempotent_replay": not created,
            "supervisor_exception": verdict.supervisor_exception,
        }
        return self._finish(ctx, "log_promise_to_pay", args, t0, True, data, None)


def tool_error_brief(res: ToolResult) -> str:
    if res.error:
        return f"{res.error.get('code')}: {res.error.get('message')}"
    return "ok"
