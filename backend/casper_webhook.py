"""
Casper token creation webhook.

The mini app calls POST /api/webhook/token-created after the user signs the transaction.
We verify the Telegram initData signature, then (in the background) wait for the transaction to
execute on Casper, look the token up on Ghostminter and send the result to the user in Telegram.
"""

import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
import re
import time
import urllib.parse
from typing import Optional

import httpx
from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)
router = APIRouter()

NETWORKS = {
    "testnet": {
        "rpc": "https://node.testnet.casper.network/rpc",
        "explorer": "https://testnet.cspr.live",
        "ghostminter_api": "https://ghostminter-api.dev.make.services/api",
        "ghostminter_ui": "https://ghostminter.dev.make.services",
    },
    "mainnet": {
        "rpc": "https://node.mainnet.casper.network/rpc",
        "explorer": "https://cspr.live",
        "ghostminter_api": "https://api.ghostminter.com/api",
        "ghostminter_ui": "https://ghostminter.com",
    },
}

# initData older than this is refused (the user may keep the mini app open while signing)
INIT_DATA_MAX_AGE_SECONDS = 24 * 3600
TX_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class TokenCreatedWebhook(BaseModel):
    tx_hash: str = Field(min_length=64, max_length=64)
    tx_data: dict  # {name, symbol, description, projectUri, iconUri, graduationThreshold, initialCreatorPurchase}
    init_data: str = Field(min_length=10)  # Telegram WebApp initData
    network: str = "testnet"


def _verify_init_data(init_data: str, bot_token: str) -> Optional[dict]:
    """Check the Telegram WebApp initData signature and return the Telegram user, or None if invalid"""
    try:
        fields = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
        received_hash = fields.pop("hash", "")
        if not received_hash:
            return None
        data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, data_check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, received_hash):
            return None
        if time.time() - int(fields.get("auth_date", "0")) > INIT_DATA_MAX_AGE_SECONDS:
            return None
        user = json.loads(fields.get("user", "{}"))
        return user if "id" in user else None
    except Exception as exc:
        logger.warning("Invalid initData: %s", exc)
        return None


async def _send_telegram_message(chat_id: int, text: str, reply_markup: Optional[dict] = None) -> bool:
    bot_token = os.getenv("BOT_TOKEN", "")
    if not bot_token:
        logger.error("BOT_TOKEN not set, cannot send the token creation notification")
        return False

    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(f"https://api.telegram.org/bot{bot_token}/sendMessage", json=payload)
        if resp.status_code != 200:
            logger.error("Telegram API error: %s %s", resp.status_code, resp.text)
            return False
        return True
    except Exception as exc:
        logger.error("Failed to send Telegram message: %s", exc)
        return False


async def _check_transaction_status(tx_hash: str, network: str) -> tuple[bool, Optional[str], Optional[str]]:
    """Read the real execution result from the Casper RPC: (success, error message, creator public key).
    A transaction still unconfirmed after ~90s counts as failed."""
    async with httpx.AsyncClient(timeout=15) as client:
        for _ in range(18):
            await asyncio.sleep(5)
            for variant in ("Version1", "Deploy"):
                try:
                    resp = await client.post(
                        NETWORKS[network]["rpc"],
                        json={
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "info_get_transaction",
                            "params": {"transaction_hash": {variant: tx_hash}},
                        },
                    )
                    result = resp.json().get("result") or {}
                except Exception as exc:
                    logger.warning("RPC error (%s): %s", variant, exc)
                    continue

                exec_info = result.get("execution_info")
                if not exec_info or not exec_info.get("execution_result"):
                    continue

                exec_result = exec_info["execution_result"]
                if "Version2" in exec_result:
                    error = exec_result["Version2"].get("error_message")
                    creator = (exec_result["Version2"].get("initiator") or {}).get("PublicKey")
                else:
                    error = (exec_result.get("Version1") or {}).get("Failure", {}).get("error_message")
                    creator = None
                return (False, error, creator) if error else (True, None, creator)

    return False, "Transaction not confirmed on-chain in time", None


def _account_hash(public_key: str) -> str:
    """Casper account hash (Ghostminter's owner_address) from a hex public key"""
    algo = {"01": "ed25519", "02": "secp256k1"}[public_key[:2]]
    return hashlib.blake2b(algo.encode() + b"\x00" + bytes.fromhex(public_key[2:]), digest_size=32).hexdigest()


async def _get_token_from_ghostminter(
    symbol: str, owner_address: Optional[str], network: str, retries: int = 5
) -> Optional[dict]:
    """Poll Ghostminter until the token is indexed (about 30 seconds)"""
    for attempt in range(retries):
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(f"{NETWORKS[network]['ghostminter_api']}/tokens?symbol={symbol}&cache=false")
            if resp.status_code == 200:
                # The API ignores ?symbol=, so filter here (list is newest first)
                matches = [
                    t for t in resp.json().get("data") or []
                    if str(t.get("symbol", "")).upper() == symbol.upper()
                    and (not owner_address or t.get("owner_address") == owner_address)
                ]
                if matches:
                    return matches[0]
        except Exception as exc:
            logger.debug("Ghostminter poll %s failed: %s", attempt + 1, exc)
        if attempt < retries - 1:
            await asyncio.sleep(5)
    return None


def _validate_token_data(token_data: dict) -> tuple[bool, Optional[str]]:
    """Ghostminter also indexes failed creations, with empty data"""
    market_cap = token_data.get("market_cap")
    contract_hash = str(token_data.get("contract_hash") or token_data.get("token_address", ""))
    if not market_cap or str(market_cap) == "0":
        return False, "Market cap is 0 - transaction likely failed"
    if not contract_hash:
        return False, "Contract hash is empty - transaction failed"
    return True, None


async def _process_token_created(chat_id: int, payload: TokenCreatedWebhook) -> None:
    net = NETWORKS[payload.network]
    tx_url = f"{net['explorer']}/transaction/{payload.tx_hash}"
    symbol = str(payload.tx_data.get("symbol", "UNKNOWN"))
    name = str(payload.tx_data.get("name", ""))
    e_name, e_symbol = html.escape(name), html.escape(symbol)
    cspr_live = {"inline_keyboard": [[{"text": "📋 View on CSPR.live", "url": tx_url}]]}

    tx_ok, tx_error, creator_key = await _check_transaction_status(payload.tx_hash, payload.network)
    if not tx_ok:
        logger.error("Transaction %s failed: %s", payload.tx_hash, tx_error)
        await _send_telegram_message(
            chat_id,
            f"<b>❌ Token Creation Failed!</b>\n\n"
            f"<b>{e_name}</b> <code>${e_symbol}</code>\n\n"
            f"Transaction: <code>{payload.tx_hash[:16]}…</code>\n"
            f"<b>Error:</b> {html.escape(str(tx_error))}\n\n"
            f"<i>Please check your wallet balance and try again.</i>",
            cspr_live,
        )
        return

    owner_address = _account_hash(creator_key) if creator_key else None
    token_data = await _get_token_from_ghostminter(symbol, owner_address, payload.network)

    if not token_data:
        await _send_telegram_message(
            chat_id,
            f"<b>✅ Transaction confirmed!</b>\n\n"
            f"<b>{e_name}</b> <code>${e_symbol}</code>\n\n"
            f"Transaction: <code>{payload.tx_hash[:16]}…</code>\n\n"
            f"<i>Your token is created on-chain. Ghostminter has not indexed it yet, it should appear there shortly.</i>",
            cspr_live,
        )
        return

    is_valid, validation_error = _validate_token_data(token_data)
    if not is_valid:
        logger.error("Token %s validation failed: %s", symbol, validation_error)
        await _send_telegram_message(
            chat_id,
            f"<b>❌ Token Creation Failed!</b>\n\n"
            f"<b>{e_name}</b> <code>${e_symbol}</code>\n\n"
            f"Transaction: <code>{payload.tx_hash[:16]}…</code>\n"
            f"<b>Reason:</b> {html.escape(str(validation_error))}\n\n"
            f"<i>Please check your wallet balance (need ~1,400 CSPR) and try again.</i>",
            cspr_live,
        )
        return

    token_addr = token_data.get("token_address", "")
    contract_hash = str(token_data.get("contract_hash", ""))
    try:
        market_cap = int(token_data.get("market_cap") or 0) / 1e9
    except (TypeError, ValueError):
        market_cap = 0

    await _send_telegram_message(
        chat_id,
        f"<b>✅ Token Created!</b>\n\n"
        f"<b>{e_name}</b>\n"
        f"Symbol: <b>${e_symbol}</b>\n"
        f"Market Cap: <b>${market_cap:.2f}</b>\n"
        f"Contract: <code>{html.escape(contract_hash[:16])}…</code>\n\n"
        f"<i>Trading is live on the bonding curve!</i>",
        {
            "inline_keyboard": [
                [{"text": "🌐 View on Ghostminter", "url": f"{net['ghostminter_ui']}/tokens/{token_addr}"}],
                [{"text": "📋 View on CSPR.live", "url": tx_url}],
            ]
        },
    )


@router.post("/api/webhook/token-created")
async def handle_token_created(payload: TokenCreatedWebhook, background_tasks: BackgroundTasks):
    """Called by the mini app once the token creation transaction was sent.
    Answers right away; waiting for the chain and notifying the user happens in the background."""
    bot_token = os.getenv("BOT_TOKEN", "")
    if not bot_token:
        raise HTTPException(status_code=503, detail="Notifications are not configured")
    if payload.network not in NETWORKS:
        raise HTTPException(status_code=400, detail="Unknown network")
    if not TX_HASH_RE.match(payload.tx_hash):
        raise HTTPException(status_code=400, detail="Invalid transaction hash")

    user = _verify_init_data(payload.init_data, bot_token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid Telegram init data")

    background_tasks.add_task(_process_token_created, int(user["id"]), payload)
    return {"accepted": True}
