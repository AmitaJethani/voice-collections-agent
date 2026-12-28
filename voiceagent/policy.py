"""Promise-to-pay policy guardrail.

Rule from the brief: a promise-to-pay is accepted only when
  - date is <= 14 days from the call date (not in the past), and
  - amount is >= 20% of the outstanding balance,
unless the account carries a `supervisor_flag`.

ASSUMPTION (documented in README): "unless supervisor flag" is read as
covering both guards; an override is always logged with reason
`supervisor_exception` so it is reviewable.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from .models import Account, format_amount

MAX_PTP_DAYS = 14
MIN_PTP_RATIO_PCT = 20


@dataclass
class PolicyVerdict:
    ok: bool
    reason_code: str = "ok"
    message: str = ""
    supervisor_exception: bool = False
    max_date_iso: str = ""
    min_amount_cents: int = 0


def max_policy_date(call_date: str) -> str:
    return (date.fromisoformat(call_date) + timedelta(days=MAX_PTP_DAYS)).isoformat()


def check_ptp_policy(
    account: Account,
    amount_cents: int,
    date_iso: str,
    call_date: str,
    *,
    supervisor_flag: Optional[bool] = None,
) -> PolicyVerdict:
    flag = account.supervisor_flag if supervisor_flag is None else supervisor_flag
    min_cents = account.min_ptp_cents
    max_date = max_policy_date(call_date)
    verdict = PolicyVerdict(
        ok=True,
        max_date_iso=max_date,
        min_amount_cents=min_cents,
    )

    try:
        d = date.fromisoformat(date_iso)
    except ValueError:
        return PolicyVerdict(False, "invalid_date", "date must be YYYY-MM-DD",
                             max_date_iso=max_date, min_amount_cents=min_cents)

    call_d = date.fromisoformat(call_date)
    if d < call_d:
        return PolicyVerdict(False, "date_in_past",
                             "promise date is before the call date",
                             max_date_iso=max_date, min_amount_cents=min_cents)

    problems: list[str] = []
    if d > date.fromisoformat(max_date):
        problems.append("ptp_date_beyond_14_days")
    if amount_cents < min_cents:
        problems.append("ptp_amount_below_20pct")
    if amount_cents > account.balance_cents:
        problems.append("ptp_amount_exceeds_outstanding")

    if not problems:
        return verdict

    # Supervisor flag overrides the date cap and the 20% floor (never the
    # outstanding-balance ceiling), and the override is logged explicitly.
    if flag and set(problems) <= {"ptp_date_beyond_14_days", "ptp_amount_below_20pct"}:
        return PolicyVerdict(
            True,
            "ok_supervisor_exception",
            "accepted under supervisor flag",
            supervisor_exception=True,
            max_date_iso=max_date,
            min_amount_cents=min_cents,
        )

    reason = problems[0] if len(problems) == 1 else "+".join(problems)
    msg = (
        f"outside policy: {reason}; allowed: date <= {max_date}, "
        f"amount >= {format_amount(min_cents)} ({MIN_PTP_RATIO_PCT}% of outstanding)"
    )
    return PolicyVerdict(False, reason, msg, max_date_iso=max_date, min_amount_cents=min_cents)


def describe_limits(account: Account, call_date: str) -> str:
    return (
        f"a date no later than {max_policy_date(call_date)} (14 days from the call date) "
        f"and an amount of at least {format_amount(account.min_ptp_cents)} {account.currency} (20% of the outstanding amount)"
    )
