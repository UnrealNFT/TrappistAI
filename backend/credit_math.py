"""Pure USD-credit debit math, shared by db.py and bot/shared_db.py (and unit-tested without a database).

Balances are credits_usd (Decimal, 6 decimals) plus legacy tokens (integers, 1 token = $0.01).
Debits use credits_usd first, then tokens. Tokens are indivisible, so the token part is rounded up
and the excess is handed back as credits: a $0.005 debit always costs exactly $0.005.
"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
from typing import Optional

TOKEN_USD = Decimal("0.01")


def to_decimal(value) -> Decimal:
    return Decimal(str(value if value is not None else 0))


@dataclass(frozen=True)
class DebitPlan:
    credits_delta: Decimal  # amount to SUBTRACT from credits_usd (negative = give back credits)
    tokens_used: int  # legacy tokens to subtract
    usd_from_credits: Decimal  # USD actually taken from credits_usd (before the token excess is returned)


def plan_debit(credits_usd, tokens, cost_usd) -> Optional[DebitPlan]:
    """Return how to debit ``cost_usd``, or None if the balance is insufficient."""
    credits = to_decimal(credits_usd)
    tokens = int(tokens or 0)
    cost = to_decimal(cost_usd)
    if cost <= 0:
        return DebitPlan(Decimal(0), 0, Decimal(0))
    if credits + Decimal(tokens) * TOKEN_USD < cost:
        return None

    from_credits = min(cost, credits)
    remaining = cost - from_credits
    tokens_used = 0
    refund = Decimal(0)
    if remaining > 0:
        tokens_used = int((remaining / TOKEN_USD).to_integral_value(rounding=ROUND_CEILING))
        refund = Decimal(tokens_used) * TOKEN_USD - remaining
    return DebitPlan(from_credits - refund, tokens_used, from_credits)
