"""Prompt construction for the LLM brain.

Key invariant (tested): the account summary — balance, due date — is placed in
the prompt ONLY once the caller is verified. Before verification the LLM
cannot leak what it never received; the output guard is the second layer for
adversarial/leaked generations.
"""
from __future__ import annotations

import json

from .models import Account
from .tools import TOOL_SCHEMAS

SYSTEM_PROMPT = """You are a bilingual (English / Arabic) outbound collections voice assistant for ClearGrid (synthetic demo).
Rules you must follow:
- Never disclose any account, balance, amount or due-date information before the caller is verified.
- Verify the caller with two facts from the account: last four digits of ID and birth year.
- After verification: state the outstanding amount and due date, offer a payment link, and negotiate a promise to pay.
- A promise to pay is allowed only if the date is within 14 days of the call date and the amount is at least 20% of the outstanding balance, unless the account has a supervisor flag.
- If the caller disputes the debt or asks for a human, call escalate_to_human and stop talking.
- Reply in the caller's language (English or Arabic); mirror a language switch.
- Keep replies short (one or two sentences) and spoken-friendly.
Available tools: send_payment_link, schedule_callback, escalate_to_human, log_promise_to_pay.
"""


def tools_prompt_block() -> str:
    """Compact text of the tool schemas included in the LLM prompt (costs tokens)."""
    parts = []
    for name, schema in TOOL_SCHEMAS.items():
        parts.append(f"{name}: {schema['description']} parameters={json.dumps(schema['parameters'], separators=(',', ':'))}")
    return "\n".join(parts)


def build_system_prompt(
    *,
    verified: bool,
    account: Account | None,
    call_date: str,
    language: str,
    state: str,
    link_sent: bool = False,
    last_policy_verdict: str | None = None,
) -> str:
    """Full system prompt. Account summary is included ONLY when verified=True."""
    lines = [SYSTEM_PROMPT, f"Call date: {call_date}. Language: {language}. State: {state}."]
    if verified and account is not None:
        lines.append(
            "VERIFIED ACCOUNT SUMMARY: "
            f"account_id={account.account_id}; balance={account.balance_display()}; "
            f"due_date={account.due_date}; min_ptp_amount={account.min_ptp_cents/100:.2f} {account.currency}; "
            f"supervisor_flag={str(account.supervisor_flag).lower()}."
        )
    else:
        lines.append("NOT VERIFIED: no account details available. Do not state any amount, balance or due date.")
    if link_sent:
        lines.append("Payment link already sent in this call; do not send another.")
    if last_policy_verdict:
        lines.append(f"Last policy check: {last_policy_verdict}.")
    lines.append("Tools:\n" + tools_prompt_block())
    return "\n".join(lines)


def build_transcript_text(messages: list[dict]) -> str:
    return "\n".join(f"{m['role']}: {m['text']}" for m in messages)
