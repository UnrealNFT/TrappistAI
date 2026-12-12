"""
Agent API: create a token on Ghostminter (Casper) without a UI.

The agent's wallet pays everything on-chain: this API only validates the request, uploads the logo and
asks Ghostminter for the UNSIGNED creation transaction. The agent signs it locally (its private key never
leaves its machine), sends it to a Casper node, then polls the status endpoint.

    POST /api/v1/agent/create-token                 -> unsigned transaction + cost
    GET  /api/v1/agent/create-token/status/{txHash} -> pending | succeeded | failed (+ token links)

On mainnet, create-token is paid with x402 (a small service fee to TrappistAI, CREATE_TOKEN_FEE_USD);
the testnet is free. Both routes are also rate limited per IP.
"""

import asyncio
import base64
import ipaddress
import json
import logging
import os
import re
from decimal import Decimal, InvalidOperation
from typing import Literal, Optional
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from slowapi import Limiter
from slowapi.util import get_remote_address

from agent_payments import (
    AGENT_PRICING_USD,
    _record_agent_payment,
    claim_agent_payment,
    create_agent_challenge,
    get_price_cspr,
    mark_agent_payment_failed,
    settle_agent_payment,
)
from casper_webhook import NETWORKS, _account_hash, _validate_token_data

logger = logging.getLogger(__name__)
router = APIRouter()
limiter = Limiter(key_func=get_remote_address)

CHAIN_NAMES = {"testnet": "casper-test", "mainnet": "casper"}
MOTES_PER_CSPR = 1_000_000_000

# Minimums enforced by Ghostminter / its contract
MIN_NAME, MIN_SYMBOL, MAX_SYMBOL, MIN_DESCRIPTION = 3, 3, 8, 10
MAX_DESCRIPTION = 280
MIN_INITIAL_BUY_CSPR = Decimal(1000)
MIN_GRADUATION_CSPR = Decimal(5000)
# Same default as the Telegram bot (Ghostminter's own site fixes the target at 100,000 CSPR)
DEFAULT_GRADUATION_CSPR = Decimal(os.getenv("GRADUATION_THRESHOLD_CSPR", "100000"))
DEFAULT_PROJECT_URI = "https://trappist.land"

MAX_LOGO_BYTES = 10 * 1024 * 1024  # Ghostminter's own upload limit
LOGO_TIMEOUT_SECONDS = 15

PUBLIC_KEY_RE = re.compile(r"^(01[0-9a-fA-F]{64}|02[0-9a-fA-F]{66})$")
TX_HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class CreateTokenRequest(BaseModel):
    network: Literal["testnet", "mainnet"] = "testnet"
    sender: str = Field(description="Public key (hex, with its 01/02 prefix) of the wallet that will sign and pay")
    name: str
    symbol: str
    description: str
    projectUri: Optional[str] = Field(default=None, description="Website or Telegram link, defaults to trappist.land")
    logoUrl: Optional[str] = Field(default=None, description="Public https image URL; uploaded to Ghostminter for you")
    iconUri: Optional[str] = Field(default=None, description="Already uploaded Ghostminter icon URL (alternative to logoUrl)")
    initialBuy: Decimal = Field(default=MIN_INITIAL_BUY_CSPR, description="Initial purchase in CSPR (minimum 1,000)")
    graduationThreshold: Optional[Decimal] = Field(default=None, description="Graduation target in CSPR (default 100,000)")
    callbackUrl: Optional[str] = Field(
        default=None,
        description="https URL called with the status answer once the token is created or failed (optional)",
    )


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=detail)


def _to_motes(cspr: Decimal) -> int:
    return int(cspr * MOTES_PER_CSPR)


def _is_cspr_amount(value: Decimal) -> bool:
    try:
        return value.is_finite() and value == value.quantize(Decimal("0.000000001"))
    except InvalidOperation:
        return False


def _check_http_url(value: str, field: str) -> str:
    value = value.strip()
    if not value.lower().startswith(("http://", "https://")) or " " in value:
        raise _bad_request(f"{field} must be a URL starting with https:// and contain no spaces")
    return value


def _validate(req: CreateTokenRequest) -> dict:
    """Check the request against Ghostminter's rules and return the normalized values"""
    name, symbol, description = req.name.strip(), req.symbol.strip().upper(), req.description.strip()
    if len(name.encode()) < MIN_NAME:
        raise _bad_request(f"name needs at least {MIN_NAME} characters")
    if not MIN_SYMBOL <= len(symbol.encode()) <= MAX_SYMBOL:
        raise _bad_request(f"symbol must be {MIN_SYMBOL} to {MAX_SYMBOL} characters")
    if not MIN_DESCRIPTION <= len(description) <= MAX_DESCRIPTION:
        raise _bad_request(f"description must be {MIN_DESCRIPTION} to {MAX_DESCRIPTION} characters")
    if not PUBLIC_KEY_RE.match(req.sender):
        raise _bad_request("sender must be a Casper public key in hex with its 01 (ed25519) or 02 (secp256k1) prefix")

    threshold = req.graduationThreshold if req.graduationThreshold is not None else DEFAULT_GRADUATION_CSPR
    if not _is_cspr_amount(req.initialBuy) or not _is_cspr_amount(threshold):
        raise _bad_request("CSPR amounts must be plain numbers with at most 9 decimals")
    if req.initialBuy < MIN_INITIAL_BUY_CSPR:
        raise _bad_request(f"initialBuy must be at least {MIN_INITIAL_BUY_CSPR:,} CSPR")
    if threshold < MIN_GRADUATION_CSPR:
        raise _bad_request(f"graduationThreshold must be at least {MIN_GRADUATION_CSPR:,} CSPR")
    if req.initialBuy >= threshold:
        raise _bad_request("initialBuy must be strictly below graduationThreshold")

    if bool(req.logoUrl) == bool(req.iconUri):
        raise _bad_request("send exactly one of logoUrl or iconUri")

    return {
        "name": name,
        "symbol": symbol,
        "description": description,
        "projectUri": _check_http_url(req.projectUri or DEFAULT_PROJECT_URI, "projectUri"),
        "buy": req.initialBuy,
        "threshold": threshold,
    }


def _upstream_error(resp: httpx.Response, what: str) -> HTTPException:
    """Ghostminter answers errors in plain text: forward client errors, hide server errors behind a 502"""
    text = resp.text.strip()[:300] or "no details"
    if 400 <= resp.status_code < 500:
        return _bad_request(f"{what}: {text}")
    logger.error("%s failed: %s %s", what, resp.status_code, text)
    return HTTPException(status_code=502, detail=f"{what} failed upstream")


async def _host_is_public(host: str) -> bool:
    """False if the host resolves to a private, loopback, link-local or otherwise non public address"""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    except OSError:
        return False
    addresses = {info[4][0].split("%")[0] for info in infos}
    return bool(addresses) and all(ipaddress.ip_address(a).is_global for a in addresses)


async def _download_logo(url: str) -> bytes:
    """Fetch the logo image. Only public https hosts are allowed, redirects are refused and the size is capped."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise _bad_request("logoUrl must be a public https URL")
    if not await _host_is_public(parsed.hostname):
        raise _bad_request("logoUrl must point to a public host")

    try:
        async with httpx.AsyncClient(timeout=LOGO_TIMEOUT_SECONDS, follow_redirects=False) as client:
            async with client.stream("GET", url) as resp:
                if resp.status_code != 200:
                    raise _bad_request(f"logoUrl answered HTTP {resp.status_code} (redirects are not followed)")
                if not resp.headers.get("content-type", "").lower().startswith("image/"):
                    raise _bad_request("logoUrl must serve an image")
                data = bytearray()
                async for chunk in resp.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_LOGO_BYTES:
                        raise _bad_request("logo is larger than 10 MiB")
    except httpx.HTTPError as exc:
        raise _bad_request(f"could not download logoUrl: {type(exc).__name__}")
    if not data:
        raise _bad_request("logoUrl returned an empty file")
    return bytes(data)


async def _upload_icon(network: str, data: bytes) -> str:
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{NETWORKS[network]['ghostminter_api']}/create/upload-icon",
                files={"file": ("logo", data)},
            )
    except httpx.HTTPError as exc:
        logger.error("Ghostminter upload unreachable: %s", exc)
        raise HTTPException(status_code=502, detail="Ghostminter is unreachable")
    if resp.status_code != 200:
        raise _upstream_error(resp, "logo upload")
    return resp.json()["location"]


async def _ghostminter_get(network: str, path: str, params: Optional[dict] = None) -> httpx.Response:
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            return await client.get(f"{NETWORKS[network]['ghostminter_api']}{path}", params=params)
    except httpx.HTTPError as exc:
        logger.error("Ghostminter unreachable: %s", exc)
        raise HTTPException(status_code=502, detail="Ghostminter is unreachable")


async def _mint_fee_motes(network: str) -> int:
    resp = await _ghostminter_get(network, "/config")
    if resp.status_code != 200:
        raise _upstream_error(resp, "config")
    return int(resp.json()["fees"]["mint"])


async def _name_or_symbol_exists(network: str, name: str, symbol: str) -> Optional[bool]:
    """Advisory only (Ghostminter does not reserve names): None when the check could not be done"""
    try:
        resp = await _ghostminter_get(network, "/create/check-exists", {"name": name, "symbol": symbol})
        return bool(resp.json()["exists"]) if resp.status_code == 200 else None
    except (HTTPException, ValueError, KeyError):
        return None


async def _balance_motes(network: str, public_key: str) -> Optional[int]:
    """Main purse balance from a Casper node. 0 if the account does not exist, None if the node is unreachable."""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.post(
                NETWORKS[network]["rpc"],
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "query_balance",
                    "params": {"purse_identifier": {"main_purse_under_public_key": public_key}},
                },
            )
        body = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Balance lookup failed: %s", exc)
        return None
    if body.get("error"):
        return 0
    try:
        return int(body["result"]["balance"])
    except (KeyError, TypeError, ValueError):
        return None


async def _build_transaction(network: str, payload: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(f"{NETWORKS[network]['ghostminter_api']}/create/get-transaction", json=payload)
    except httpx.HTTPError as exc:
        logger.error("Ghostminter build unreachable: %s", exc)
        raise HTTPException(status_code=502, detail="Ghostminter is unreachable")
    if resp.status_code != 201:
        raise _upstream_error(resp, "token creation")
    return resp.json()


def _fee_required(network: str) -> bool:
    """The service fee applies to mainnet only; 0 in CREATE_TOKEN_FEE_USD turns it off"""
    return network == "mainnet" and AGENT_PRICING_USD.get("token", 0) > 0


async def _run_blocking(func, *args):
    return await asyncio.get_running_loop().run_in_executor(None, func, *args)


async def _service_fee_cspr() -> Decimal:
    try:
        return Decimal(str(await _run_blocking(get_price_cspr, "token")))
    except Exception as exc:
        logger.error("Pricing unavailable: %s", exc)
        raise HTTPException(status_code=503, detail="Pricing unavailable, try again shortly")


def _payment_required_response(fee_cspr: Decimal) -> JSONResponse:
    resource_url = "/api/v1/agent/create-token"
    challenge = create_agent_challenge("token", resource_url, "Create a Casper token (service fee)")
    return JSONResponse(
        status_code=402,
        content={
            "error": "payment_required",
            "message": "The request is valid. Pay the service fee with a native CSPR transfer on mainnet, "
                       "then repeat the same request with the PAYMENT-SIGNATURE header.",
            "resource": resource_url,
            "costUsd": AGENT_PRICING_USD["token"],
            "costCspr": float(fee_cspr),
        },
        headers={
            "PAYMENT-REQUIRED": challenge,
            "Access-Control-Expose-Headers": "PAYMENT-REQUIRED, PAYMENT-RESPONSE",
        },
    )


async def _settle_service_fee(payment_signature: str, sender: str) -> dict:
    """Verify the proof on-chain and reserve the payment for this request (it must come from `sender`)"""
    try:
        proof = json.loads(base64.b64decode(payment_signature).decode())
    except Exception:
        raise _bad_request("invalid PAYMENT-SIGNATURE header")
    deploy_json = proof.get("deployJson") or proof.get("deploy")
    wallet = str(proof.get("wallet") or sender).lower().strip()
    if not deploy_json:
        raise _bad_request("missing deployJson in the payment proof")
    if wallet != sender.lower():
        raise _bad_request("the payment proof must come from the wallet creating the token (sender)")

    try:
        settlement = await settle_agent_payment(deploy_json, wallet, "token", expected_payer=sender)
    except ValueError as exc:
        raise _bad_request(str(exc))
    except Exception as exc:
        logger.error("Service fee settlement error: %s", exc)
        raise HTTPException(status_code=502, detail="Could not verify the payment, retry with the same proof")

    claimed = await _run_blocking(
        claim_agent_payment, settlement["deploy_hash"], settlement["wallet"], settlement["amount_cspr"],
        settlement["amount_motes"], "token", settlement["cost_usd"],
    )
    if not claimed:
        raise _bad_request("Deploy hash already used")
    return settlement


@router.post("/api/v1/agent/create-token")
@limiter.limit("10/minute")
async def create_token(
    request: Request,
    req: CreateTokenRequest,
    payment_signature: Optional[str] = Header(None, alias="PAYMENT-SIGNATURE"),
):
    """Validate, upload the logo and return the UNSIGNED creation transaction.

    The wallet in `sender` signs it locally and sends it to a Casper node; it then pays the mint fee and
    the initial purchase on-chain (Ghostminter does not use x402).

    On mainnet the service itself is paid with x402: the first call (no proof) is answered with
    HTTP 402 once the request is valid, then the call is repeated with the PAYMENT-SIGNATURE header.
    The testnet is free.
    """
    values = _validate(req)
    callback_url = await _validate_callback_url(req.callbackUrl) if req.callbackUrl else None
    network = req.network
    fee_required = _fee_required(network)
    fee_cspr = await _service_fee_cspr() if fee_required else Decimal(0)
    warnings: list[str] = []

    # Cheap checks first, so an unfunded wallet or an invalid request is never charged nor uploaded
    mint_fee = await _mint_fee_motes(network)
    required = mint_fee + _to_motes(values["buy"])
    balance = await _balance_motes(network, req.sender)
    # Without a proof the service fee is still to be paid from the same wallet (plus the transfer gas)
    needed = required + (_to_motes(fee_cspr) + MOTES_PER_CSPR if fee_required and not payment_signature else 0)
    if balance is None:
        warnings.append("Could not read your balance from the Casper node, make sure it covers the total cost.")
    elif balance < needed:
        raise _bad_request(
            f"insufficient balance on {network}: the wallet holds {Decimal(balance) / MOTES_PER_CSPR:,.2f} CSPR, "
            f"it needs at least {Decimal(needed) / MOTES_PER_CSPR:,.2f} CSPR "
            f"(initial buy + mint fee{' + service fee' if needed > required else ''})"
        )

    if await _name_or_symbol_exists(network, values["name"], values["symbol"]):
        warnings.append("A token with this name or symbol already exists on Ghostminter (names are not unique).")

    settlement = None
    if fee_required:
        if not payment_signature:
            return _payment_required_response(fee_cspr)
        settlement = await _settle_service_fee(payment_signature, req.sender)

    try:
        icon_uri = _check_http_url(req.iconUri, "iconUri") if req.iconUri else await _upload_icon(
            network, await _download_logo(req.logoUrl)
        )
        built = await _build_transaction(
            network,
            {
                "sender": req.sender,
                "name": values["name"],
                "symbol": values["symbol"],
                "description": values["description"],
                "projectUri": values["projectUri"],
                "iconUri": icon_uri,
                "socialLinks": {},
                "marketType": "bonding",
                "sellLocked": False,
                "graduationThreshold": str(_to_motes(values["threshold"])),
                "graduationEarliestTime": 0,
                "initialCreatorPurchase": str(_to_motes(values["buy"])),
            },
        )
    except Exception as exc:
        if settlement:
            # Nothing was delivered: the same proof can be used again for a retry
            await _run_blocking(mark_agent_payment_failed, settlement["deploy_hash"], f"create-token: {exc}")
        raise

    payment_fee = int(built["paymentFee"])
    total = payment_fee + _to_motes(values["buy"])
    tx_hash = built["txHash"]
    if settlement:
        try:
            await _run_blocking(
                _record_agent_payment,
                settlement["deploy_hash"], settlement["wallet"], settlement["amount_cspr"],
                settlement["amount_motes"], "token", settlement["cost_usd"], tx_hash,
            )
        except Exception as exc:
            logger.warning("Could not record the delivered create-token payment: %s", exc)
    response = {
        "network": network,
        "chainName": CHAIN_NAMES[network],
        "transaction": built["transaction"],
        "txHash": tx_hash,
        "iconUri": icon_uri,
        "costCspr": {
            "initialBuy": str(values["buy"]),
            "mintFee": str(Decimal(payment_fee) / MOTES_PER_CSPR),
            "total": str(Decimal(total) / MOTES_PER_CSPR),
        },
        "balanceCspr": None if balance is None else str(Decimal(balance) / MOTES_PER_CSPR),
        "warnings": warnings,
        "next": {
            "sign": "Sign the transaction locally with the private key of `sender` (never send it to this API).",
            "submit": f"Send the signed transaction to a Casper node, for example {NETWORKS[network]['rpc']}",
            "deadline": "Submit within 30 minutes: Ghostminter only keeps the token metadata that long.",
            "status": f"/api/v1/agent/create-token/status/{tx_hash}?network={network}&symbol={values['symbol']}",
        },
    }
    if settlement:
        response["serviceFee"] = {
            "cspr": str(settlement["amount_cspr"]),
            "usd": settlement["cost_usd"],
            "paymentTx": settlement["deploy_hash"],
        }
    if callback_url:
        _start_callback(network, tx_hash, values["symbol"], callback_url)
        response["callback"] = {
            "url": callback_url,
            "message": "We will POST the status answer to this URL once the token is created or has failed. "
                       "Treat it as a notification and confirm with the status endpoint.",
            "waitsMinutes": CALLBACK_MAX_WAIT_SECONDS // 60,
        }
    return response


async def _execution_state(network: str, tx_hash: str) -> tuple[str, Optional[str], Optional[str]]:
    """One look at the node: ('pending' | 'succeeded' | 'failed', error message, creator public key)"""
    async with httpx.AsyncClient(timeout=15) as client:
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
            except (httpx.HTTPError, ValueError):
                continue

            exec_result = (result.get("execution_info") or {}).get("execution_result")
            if not exec_result:
                continue
            if "Version2" in exec_result:
                error = exec_result["Version2"].get("error_message")
                creator = (exec_result["Version2"].get("initiator") or {}).get("PublicKey")
            else:
                error = (exec_result.get("Version1") or {}).get("Failure", {}).get("error_message")
                creator = None
            return ("failed", error, creator) if error else ("succeeded", None, creator)
    return "pending", None, None


@router.get("/api/v1/agent/create-token/status/{tx_hash}")
@limiter.limit("60/minute")
async def create_token_status(
    request: Request, tx_hash: str, network: Literal["testnet", "mainnet"] = "testnet", symbol: Optional[str] = None
):
    """Where a creation transaction stands. Poll every few seconds until `state` is no longer `pending`."""
    if not TX_HASH_RE.match(tx_hash):
        raise _bad_request("tx_hash must be 64 hex characters")
    return await _token_status(network, tx_hash, symbol)


async def _token_status(network: str, tx_hash: str, symbol: Optional[str]) -> dict:
    state, error, creator = await _execution_state(network, tx_hash)
    net = NETWORKS[network]
    response = {
        "network": network,
        "txHash": tx_hash,
        "state": state,
        "explorerUrl": f"{net['explorer']}/transaction/{tx_hash}",
    }
    if state == "pending":
        response["message"] = "Not executed yet (or not submitted yet). Check again in a few seconds."
        return response
    if state == "failed":
        response["error"] = error
        return response

    # Executed: find the token in Ghostminter's index (it can take a few seconds to appear)
    owner = _account_hash(creator) if creator else None
    resp = await _ghostminter_get(network, "/tokens", {"cache": "false"})
    matches = []
    if resp.status_code == 200:
        matches = [
            t for t in resp.json().get("data") or []
            if (not owner or t.get("owner_address") == owner)
            and (not symbol or str(t.get("symbol", "")).upper() == symbol.strip().upper())
        ]
    if not matches:
        response["indexed"] = False
        response["message"] = "Transaction succeeded. Ghostminter has not indexed the token yet, check again shortly."
        return response

    token = matches[0]
    valid, reason = _validate_token_data(token)
    if not valid:
        response["state"] = "failed"
        response["error"] = reason
        return response
    response.update(
        indexed=True,
        name=token.get("name"),
        symbol=token.get("symbol"),
        tokenAddress=token.get("token_address"),
        contractHash=token.get("contract_hash"),
        ghostminterUrl=f"{net['ghostminter_ui']}/tokens/{token.get('token_address', '')}",
    )
    return response


# ---------------------------------------------------------------------------
# Optional callback: we call the agent once the token exists (or the creation failed)
# ---------------------------------------------------------------------------
CALLBACK_MAX_WAIT_SECONDS = 35 * 60  # a bit longer than the 30 minutes Ghostminter keeps the metadata
MAX_PENDING_CALLBACKS = 100
CALLBACK_RETRY_DELAYS = (2, 10, 30)
_pending_callbacks: set = set()


async def _resolve_public_ip(host: str) -> Optional[str]:
    """First address of the host if every address it resolves to is public, else None"""
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    except OSError:
        return None
    addresses = sorted({info[4][0].split("%")[0] for info in infos})
    if not addresses or not all(ipaddress.ip_address(a).is_global for a in addresses):
        return None
    return addresses[0]


async def _validate_callback_url(url: str) -> str:
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or " " in url or len(url) > 500:
        raise _bad_request("callbackUrl must be an https URL")
    if parsed.username or parsed.password or parsed.port not in (None, 443):
        raise _bad_request("callbackUrl cannot hold credentials or use a port other than 443")
    if not await _resolve_public_ip(parsed.hostname):
        raise _bad_request("callbackUrl must point to a public host")
    if len(_pending_callbacks) >= MAX_PENDING_CALLBACKS:
        raise HTTPException(status_code=503, detail="Too many pending callbacks, try again later or poll the status")
    return url


async def _post_callback(url: str, payload: dict) -> bool:
    """POST the payload once. The connection is pinned to the address checked just before (no DNS rebinding),
    redirects are not followed."""
    parsed = urlparse(url)
    ip = await _resolve_public_ip(parsed.hostname)
    if not ip:
        return False
    target = parsed._replace(netloc=f"[{ip}]" if ":" in ip else ip).geturl()
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
            resp = await client.post(
                target, json=payload, headers={"Host": parsed.hostname},
                extensions={"sni_hostname": parsed.hostname},
            )
        return 200 <= resp.status_code < 300
    except httpx.HTTPError as exc:
        logger.warning("Callback to %s failed: %s", parsed.hostname, type(exc).__name__)
        return False


async def _deliver_callback(url: str, payload: dict) -> None:
    for delay in (0, *CALLBACK_RETRY_DELAYS):
        await asyncio.sleep(delay)
        if await _post_callback(url, payload):
            return
    logger.warning("Callback for %s was not delivered", payload.get("txHash"))


async def _watch_and_notify(network: str, tx_hash: str, symbol: str, url: str, poll_seconds: float = 10) -> None:
    """Follow the transaction until the token is indexed or the creation failed, then call the agent back"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CALLBACK_MAX_WAIT_SECONDS
    delay = poll_seconds
    while loop.time() < deadline:
        await asyncio.sleep(delay)
        delay = min(delay + 5, 30)  # be gentle with the node while the agent has not sent the transaction yet
        try:
            status = await _token_status(network, tx_hash, symbol)
        except Exception as exc:
            logger.warning("Callback watcher could not read the status: %s", type(exc).__name__)
            continue
        if status["state"] == "failed" or (status["state"] == "succeeded" and status.get("indexed")):
            await _deliver_callback(url, status)
            return
    await _deliver_callback(url, {
        "network": network, "txHash": tx_hash, "state": "expired",
        "message": "The transaction was not seen on-chain in time. Create the token again if needed.",
    })


def _start_callback(network: str, tx_hash: str, symbol: str, url: str) -> None:
    task = asyncio.get_running_loop().create_task(_watch_and_notify(network, tx_hash, symbol, url))
    _pending_callbacks.add(task)
    task.add_done_callback(_pending_callbacks.discard)
