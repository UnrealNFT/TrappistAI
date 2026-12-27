import sys
from decimal import Decimal as D
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from credit_math import plan_debit  # noqa: E402


def apply(credits, tokens, cost):
    plan = plan_debit(credits, tokens, cost)
    assert plan is not None
    return D(str(credits)) - plan.credits_delta, tokens - plan.tokens_used


def total(credits, tokens):
    return credits + D(tokens) * D("0.01")


def test_sub_cent_debit_from_credits_is_not_rounded_away():
    assert apply(D("2.40"), 0, 0.005) == (D("2.395"), 0)


def test_sub_cent_debit_from_tokens_costs_exactly_half_a_cent():
    credits, tokens = apply(D("0"), 10, 0.005)
    assert (credits, tokens) == (D("0.005"), 9)
    assert total(D("0"), 10) - total(credits, tokens) == D("0.005")


def test_mixed_balance_uses_credits_first_then_tokens():
    credits, tokens = apply(D("0.003"), 10, 0.005)
    assert total(D("0.003"), 10) - total(credits, tokens) == D("0.005")
    assert tokens == 9


@pytest.mark.parametrize("credits,tokens,cost", [
    (D("0"), 0, 0.005), (D("0.004"), 0, 0.005), (D("0"), 0, 0.01),
])
def test_insufficient_balance_returns_none(credits, tokens, cost):
    assert plan_debit(credits, tokens, cost) is None


def test_exact_balance_can_be_spent():
    assert apply(D("0.005"), 0, 0.005) == (D("0"), 0)


def test_float_and_none_inputs_do_not_raise():
    assert plan_debit(None, None, 0.005) is None
    assert plan_debit(1.1, 0, 0.35) is not None


def test_repeated_debits_are_exact():
    credits, tokens = D("1.00"), 0
    for _ in range(200):
        credits, tokens = apply(credits, tokens, 0.005)
    assert credits == D("0.000")
