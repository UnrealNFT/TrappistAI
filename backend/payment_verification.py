"""One strict check for every way of buying credits with a CSPR transfer.

A deploy that merely *succeeded* proves nothing: anyone can send a few CSPR to their own second account. A payment
only counts when, on the chain, it is a native transfer TO one of our treasury wallets, FROM the wallet that claims
it, for at least the expected amount. The credit is computed here from the on-chain amount, never from the request.
"""
import os
from typing import Any, Dict, Iterable, Optional

import agent_payments as ap

MIN_CREDIT_USD = 0.01


class PaymentPending(Exception):
    """The deploy is not executed yet: try again in a minute"""


def treasuries() -> set:
    """Every wallet allowed to receive credit purchases (public keys, lower case)"""
    keys = {
        ap.TREASURY_WALLET,
        os.getenv("RECEIVER_WALLET", ""),
        os.getenv("X402_MAINNET_TREASURY_WALLET", "0202e5a88e2baf0306484eced583f8642902752668b4b91070dc2abd01d6304d2cd8"),
    }
    return {key.lower().strip() for key in keys if key and key.strip()}


def check_treasury_transfer(
    deploy: Optional[Dict[str, Any]],
    allowed_targets: Iterable[str],
    wallet: Optional[str] = None,
    min_motes: int = 0,
) -> Dict[str, Any]:
    """Return ``{"payer", "amount_motes"}`` of a native transfer to a treasury, or raise ValueError"""
    if not isinstance(deploy, dict):
        raise ValueError("Could not read the deploy from the chain")
    payer = str((deploy.get("header") or {}).get("account", "")).lower().strip()
    if not payer:
        raise ValueError("Could not find who paid")
    if wallet is not None and payer != wallet.lower().strip():
        raise ValueError("The payment was not made by this wallet")
    target = ap._extract_transfer_target(deploy)
    if not target or target not in {t.lower().strip() for t in allowed_targets}:
        raise ValueError("This is not a payment to the TrappistAI treasury")
    amount = ap._extract_transfer_amount(deploy)
    if amount is None or amount <= 0:
        raise ValueError("Could not read the transferred amount")
    if amount < min_motes:
        raise ValueError(f"Insufficient payment: sent {amount} motes, required {min_motes} motes")
    return {"payer": payer, "amount_motes": amount}


def execution_error(result: Dict[str, Any]) -> Optional[str]:
    """The on-chain failure message of an executed deploy (None if it succeeded), PaymentPending if not executed"""
    execution = ap._extract_execution_result(result)
    if not isinstance(execution, dict):
        raise PaymentPending()
    version2 = execution.get("Version2")
    if isinstance(version2, dict):
        return version2.get("error_message")
    if "Failure" in execution:
        return execution["Failure"].get("error_message", "Unknown error")
    return None


async def credit_deploy(deploy_hash: str, wallet: Optional[str], rate: float, credit) -> Dict[str, Any]:
    """Verify a mainnet payment on the chain and credit its USD value to the payer.

    ``credit`` is ``db.process_payment_usd``. Raises ValueError (message safe to show) or PaymentPending.
    Idempotent: a deploy is credited once (``credited`` is False when it already was).
    """
    clean = deploy_hash.lower().strip().replace("hash-", "").replace("deploy-", "")
    if len(clean) != 64:
        raise ValueError("Invalid deploy hash")
    try:
        result = await ap._rpc_call("info_get_deploy", {"deploy_hash": clean})
    except Exception:
        raise ValueError("Deploy not found on the blockchain yet. Wait a minute and try again.")

    error = execution_error(result)
    if error:
        raise ValueError(f"Payment failed on blockchain: {error}")
    paid = check_treasury_transfer(result.get("deploy"), treasuries(), wallet)

    if rate <= 0:
        raise ValueError("Unable to fetch the CSPR/USD rate, try again later")
    amount_cspr = paid["amount_motes"] / 1e9
    amount_usd = round(amount_cspr * rate, 2)
    if amount_usd < MIN_CREDIT_USD:
        raise ValueError(f"Payment too small (minimum ${MIN_CREDIT_USD:.2f})")

    credited = await credit(
        wallet_address=paid["payer"], tx_hash=clean, amount_cspr=amount_cspr, amount_usd=amount_usd,
        package_name=f"Custom ({amount_cspr:g} CSPR)",
    )
    return {"deployHash": clean, "payer": paid["payer"], "amountCspr": amount_cspr, "amountUsd": amount_usd,
            "credited": bool(credited)}
