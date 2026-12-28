"""Synthetic mock accounts. No real customer data anywhere in this repo."""
from __future__ import annotations

from .models import Account

# Call date is 2026-12-28: both accounts below are overdue (due dates in the past).
ACCOUNTS: dict[str, Account] = {
    "ACC-1001": Account(
        account_id="ACC-1001",
        last4_id="4821",
        birth_year=1984,
        balance_cents=124000,  # 1,240.00 AED
        due_date="2026-12-01",
        currency="AED",
        supervisor_flag=False,
        first_name="Synthetic Customer A",
    ),
    "ACC-1002": Account(
        account_id="ACC-1002",
        last4_id="7734",
        birth_year=1990,
        balance_cents=86050,  # 860.50 AED
        due_date="2026-12-10",
        currency="AED",
        supervisor_flag=True,  # supervisor-flagged: policy exception path
        first_name="Synthetic Customer B",
    ),
    "ACC-1003": Account(
        account_id="ACC-1003",
        last4_id="5510",
        birth_year=1978,
        balance_cents=45000,  # 450.00 AED
        due_date="2026-12-15",
        currency="AED",
        supervisor_flag=False,
        first_name="Synthetic Customer C",
    ),
}


def get_account(account_id: str) -> Account:
    if account_id not in ACCOUNTS:
        raise KeyError(f"unknown synthetic account: {account_id}")
    return ACCOUNTS[account_id]
