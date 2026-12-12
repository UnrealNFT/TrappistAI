"""
Agent x402 payment layer for TrappistAI.

This module implements the server-side x402 protocol for AI agents that want
 to use TrappistAI generation services without buying a token credit pack.

Flow:
1. Agent POSTs /api/v1/agent/generate/image with no proof.
2. Server returns HTTP 402 + PAYMENT-REQUIRED header with a native-CSPR
   transfer requirement priced in USD and converted to CSPR in real time.
3. Agent signs and broadcasts a native CSPR transfer to TREASURY_WALLET for
   the exact amount shown, on mainnet (chain_name='casper').
4. Agent re-posts the same request with header PAYMENT-SIGNATURE containing
   base64({"deployJson": <signed deploy>, "wallet": <payer public key hex>}).
5. Server verifies the deploy on-chain, checks the amount and recipient,
   records the payment idempotently, and runs the generation.

This is intentionally separate from the human token-credit flow and from the
CEP-18/WCSPR x402 path so that nothing existing is touched.
"""
import os
import json
import base64
import asyncio
from datetime import datetime
from decimal import Decimal
from typing import Optional, Dict, Any

import httpx
from urllib.parse import urlparse

try:
    from sqlalchemy import text as sqlalchemy_text  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - optional dependency in some envs
    sqlalchemy_text = None  # type: ignore[assignment]

from prices import get_cspr_usd_rate
from db import get_db_session


# ---------------------------------------------------------------------------
# DNS-over-HTTPS resolver (for environments with broken UDP DNS, e.g. Render)
# ---------------------------------------------------------------------------
_DOH_PROVIDERS = [
    "https://dns.google/resolve",
    "https://cloudflare-dns.com/dns-query",
]


def _resolve_via_doh(hostname: str) -> Optional[str]:
    """Resolve a hostname A record using DNS-over-HTTPS over plain HTTP."""
    for provider in _DOH_PROVIDERS:
        try:
            r = httpx.get(
                provider,
                params={"name": hostname, "type": "A"},
                headers={"Accept": "application/dns-json"},
                timeout=15.0,
                follow_redirects=True,
            )
            r.raise_for_status()
            data = r.json()
            if data.get("Status") != 0:
                continue
            answers = data.get("Answer", [])
            for answer in answers:
                if answer.get("type") == 1:
                    return answer["data"]
            # If no direct A record, follow the CNAME chain.
            for answer in answers:
                if answer.get("type") == 5:
                    ip = _resolve_via_doh(answer["data"].rstrip("."))
                    if ip:
                        return ip
        except Exception as e:
            print(f"⏳ DoH resolver {provider} failed for {hostname}: {e}")
    return None


def _resolve_hostname(hostname: str) -> Optional[str]:
    """Try system DNS, then DoH."""
    try:
        import socket
        socket.getaddrinfo(hostname, None)
        return None  # System DNS works, no IP override needed.
    except OSError:
        return _resolve_via_doh(hostname)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
TREASURY_WALLET = os.getenv(
    "TREASURY_WALLET",
    "0202e5a88e2baf0306484eced583f8642902752668b4b91070dc2abd01d6304d2cd8",
).lower().strip()

# Must be mainnet for real money.
AGENT_CHAIN_NAME = os.getenv("AGENT_CHAIN_NAME", "casper")

CASPER_RPC_URL = os.getenv("CASPER_RPC_URL", "https://node.mainnet.casper.network/rpc")

# Fallback endpoints tried in order if the primary RPC fails to resolve.
# The IP entries are hard-coded current A-records for node.mainnet.casper.network
# so the backend can still verify payments when Render DNS is broken.
CASPER_RPC_FALLBACKS = [
    "https://node.mainnet.casper.network/rpc",
    "https://52.44.180.130/rpc",
    "https://98.86.11.64/rpc",
]

# Prices in USD.  They are converted to CSPR at request time using the live
# CSPR/USD rate (CoinGecko primary, with Kraken/CryptoCompare/CMC fallbacks).
#
# Real WaveSpeed costs (verified Oct 2026):
#   image : FLUX Schnell              -> $0.003/run
#   tts   : Edge-TTS (Microsoft)      -> free (infra only)
#   remove_bg: WaveSpeed bg remover   -> $0.004/run
#   llm   : GLM 4.7 Flash (OpenRouter)-> ~$0.0605/M in, $0.40/M out
#   music : HeartMuLa / MiniMax 2.5   -> $0.10 / $0.15 per run
#   3d    : Hunyuan v3.1 / Tripo v2.5 -> $0.10-0.27 / $0.36 per run
#   video : Seedance v1.5 Pro fast    -> ~$0.36 (5s) up to $0.72 (10s+audio)
#
# Target margin: ~x2-3.5 on cost (reasonable for agent API resale).
AGENT_PRICING_USD: Dict[str, float] = {
    "image": 0.01,
    "edit_image": 0.03,  # FLUX Kontext Dev costs ~$0.025 on WaveSpeed
    "music": 0.35,
    "3d": 0.75,
    "video": 0.50,  # base 5s block — actual price is dynamic, see get_video_price_usd()
    "tts": 0.005,
    "remove_bg": 0.015,  # WaveSpeed image-background-remover costs ~$0.004
    "llm": 0.005,  # one GLM 4.7 Flash completion, capped below $0.0035 of OpenRouter cost (see agent_llm.py)
    # Service fee of POST /api/v1/agent/create-token on mainnet (0 disables the fee)
    "token": float(os.getenv("CREATE_TOKEN_FEE_USD", "0.10")),
}

# Minimum CSPR price to avoid microscopic amounts if CSPR moons.
# (~50% of the CSPR value at the time of pricing, CSPR ~ $0.0021)
MIN_CSPR_PRICE: Dict[str, float] = {
    "image": 1.0,
    "edit_image": 16.0,
    "music": 80.0,
    "3d": 150.0,
    "video": 200.0,
    "tts": 0.5,
    "remove_bg": 3.0,
    "llm": 1.0,
    "token": 20.0,
}

X402_VERSION = 1
X402_MEMO_PREFIX = "TrappistAI agent"


# ---------------------------------------------------------------------------
# Pricing helpers
# ---------------------------------------------------------------------------
def get_resource_price(resource: str) -> float:
    """Return the USD price for a resource."""
    if resource not in AGENT_PRICING_USD:
        raise ValueError(f"Unknown resource: {resource}")
    return AGENT_PRICING_USD[resource]


def usd_to_cspr(usd_amount: float) -> float:
    """Convert USD amount to CSPR using the live rate (CoinGecko + fallbacks)."""
    rate = get_cspr_usd_rate()
    if rate <= 0:
        raise ValueError("Invalid CSPR/USD rate")
    return usd_amount / rate


def get_price_cspr(resource: str, price_usd: Optional[float] = None) -> float:
    """Return the final CSPR price for a resource, floored by MIN_CSPR_PRICE.

    price_usd overrides the flat AGENT_PRICING_USD price (dynamic pricing,
    e.g. video billed per duration block).
    """
    usd = price_usd if price_usd is not None else get_resource_price(resource)
    cspr = usd_to_cspr(usd)
    return max(cspr, MIN_CSPR_PRICE.get(resource, 0.0))


def get_video_price_usd(duration: int) -> float:
    """Dynamic video price: $0.50 per 5-second block, SAME price with or
    without audio — mirrors the Telegram bot (25 tokens / 5s, 50 / 10s).

    Cost (Seedance v1.5 Pro fast): ~$0.36 (5s+audio) up to ~$0.72 (10s+audio)
    -> ~39% margin even on the worst-case configuration.
    """
    blocks = max(1, int(duration) // 5)
    return round(0.50 * blocks, 4)


def get_3d_price_usd(with_texture: bool) -> float:
    """Dynamic 3D price: $0.50 without texture (Hunyuan v3.1, cost ~$0.10-0.27),
    $0.75 with texture (Tripo3D v2.5, cost $0.36).
    Parity with the website/TG bot: 25 / 35 tokens.
    """
    return 0.75 if with_texture else 0.50


def cspr_to_motes(cs: float) -> str:
    """Return a string of motes (1 CSPR = 1e9 motes) without scientific notation."""
    return str(int(Decimal(str(cs)) * Decimal("1_000_000_000")))


# ---------------------------------------------------------------------------
# x402 challenge
# ---------------------------------------------------------------------------
def create_agent_challenge(
    resource: str,
    resource_url: str,
    description: str,
    price_usd: Optional[float] = None,
) -> str:
    """Build the base64-encoded PAYMENT-REQUIRED header for an agent request.

    price_usd overrides the flat resource price (dynamic pricing, e.g. video).
    """
    usd = price_usd if price_usd is not None else get_resource_price(resource)
    cspr = get_price_cspr(resource, price_usd)
    amount_motes = cspr_to_motes(cspr)

    payload = {
        "x402Version": X402_VERSION,
        "error": "payment_required",
        "resource": {
            "url": resource_url,
            "description": description,
            "mimeType": "application/json",
        },
        "accepts": [
            {
                "scheme": "exact",
                "network": f"casper:{AGENT_CHAIN_NAME}",
                "asset": "CSPR",
                "amount": amount_motes,
                "payTo": TREASURY_WALLET,
                "resource": resource_url,
                "description": description,
                "extra": {
                    "symbol": "CSPR",
                    "decimals": "9",
                    "usdPrice": str(usd),
                    "csprPrice": f"{cspr:.6f}",
                    "memo": f"{X402_MEMO_PREFIX}: {description}",
                },
            }
        ],
    }
    return base64.b64encode(json.dumps(payload).encode()).decode()


def create_payment_response(deploy_hash: str, url: str, cost_cspr: float, cost_usd: float) -> str:
    """Build the base64-encoded PAYMENT-RESPONSE header returned on success."""
    payload = {
        "status": "settled",
        "transactionHash": deploy_hash,
        "resourceUrl": url,
        "costCspr": f"{cost_cspr:.6f}",
        "costUsd": f"{cost_usd:.6f}",
        "timestamp": int(datetime.utcnow().timestamp()),
    }
    return base64.b64encode(json.dumps(payload).encode()).decode()


# ---------------------------------------------------------------------------
# On-chain verification helpers
# ---------------------------------------------------------------------------
def _build_rpc_url(url: str) -> tuple[str, Optional[str]]:
    """
    Return the URL to use for the RPC call and an optional Host header override.
    If the system DNS cannot resolve the hostname, we resolve it via DNS-over-HTTPS
    and connect by IP while preserving the original Host header.
    """
    parsed = urlparse(url)
    hostname = parsed.hostname
    if not hostname:
        return url, None

    # If it's already an IP, no need to override.
    try:
        import socket
        socket.inet_aton(hostname)
        return url, None
    except OSError:
        pass

    ip = _resolve_hostname(hostname)
    if ip:
        netloc = f"{ip}:{parsed.port}" if parsed.port else ip
        replaced = parsed._replace(netloc=netloc).geturl()
        print(f"  Resolved {hostname} -> {ip} via DoH")
        return replaced, hostname
    return url, None


async def _rpc_call_single(url: str, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Make a single JSON-RPC call to one Casper node URL."""
    call_url, host_override = _build_rpc_url(url)
    headers = {"Content-Type": "application/json"}
    if host_override:
        headers["Host"] = host_override

    async with httpx.AsyncClient(timeout=30.0, verify=False) as client:
        r = await client.post(
            call_url,
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        )
        r.raise_for_status()
        data = r.json()
    if "error" in data:
        raise ValueError(data["error"].get("message", str(data["error"])))
    return data.get("result", {})


async def _rpc_call(method: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Make a JSON-RPC call to the Casper node, falling back to alternate endpoints."""
    endpoints = [CASPER_RPC_URL] + CASPER_RPC_FALLBACKS
    last_error = None
    for url in endpoints:
        try:
            return await _rpc_call_single(url, method, params)
        except Exception as e:
            last_error = e
            print(f"⏳ RPC fallback {url} failed: {e}")
    if last_error is not None:
        raise last_error
    raise RuntimeError("Unable to reach the Casper RPC endpoint")


def _extract_execution_result(result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return the execution_result dict, handling Casper 1.x and 2.0 formats."""
    if isinstance(result.get("execution_info"), dict):
        er = result["execution_info"].get("execution_result")
        if isinstance(er, dict):
            return er
    elif isinstance(result.get("execution_results"), list) and result["execution_results"]:
        first = result["execution_results"][0]
        if isinstance(first, dict):
            return first.get("result")
    return None


def _extract_transfer_amount(deploy: Dict[str, Any]) -> Optional[int]:
    """Return the transfer amount in motes from a native CSPR transfer deploy."""
    session = deploy.get("session", {})
    transfer = session.get("Transfer") or session.get("transfer")
    if not transfer or not isinstance(transfer, dict):
        return None
    args = transfer.get("args", [])
    for arg in args:
        if isinstance(arg, (list, tuple)) and len(arg) >= 2 and arg[0] == "amount":
            parsed = arg[1].get("parsed") if isinstance(arg[1], dict) else None
            if parsed is not None:
                return int(parsed)
    return None


def _extract_transfer_target(deploy: Dict[str, Any]) -> Optional[str]:
    """Return the target public key / hash of a native CSPR transfer deploy."""
    session = deploy.get("session", {})
    transfer = session.get("Transfer") or session.get("transfer")
    if not transfer or not isinstance(transfer, dict):
        return None
    args = transfer.get("args", [])
    for arg in args:
        if isinstance(arg, (list, tuple)) and len(arg) >= 2 and arg[0] == "target":
            parsed = arg[1].get("parsed") if isinstance(arg[1], dict) else None
            if parsed:
                return str(parsed).lower().strip()
    return None


def _extract_deploy_hash(deploy: Dict[str, Any]) -> Optional[str]:
    """Return the deploy hash from a deploy dict."""
    if isinstance(deploy.get("hash"), str):
        return deploy["hash"].lower().strip()
    return None


# ---------------------------------------------------------------------------
# Idempotency / persistence
# ---------------------------------------------------------------------------
def _is_payment_used(deploy_hash: str) -> bool:
    """Check whether a deploy hash has already been used for an agent payment.

    A payment marked 'failed' (generation failed, refundable) does NOT count
    as used: the agent may retry with the same deploy hash.
    """
    if sqlalchemy_text is None:
        return False

    clean_hash = deploy_hash.lower().strip().replace("hash-", "").replace("deploy-", "")
    with get_db_session() as conn:
        row = conn.execute(
            sqlalchemy_text(
                "SELECT id FROM agent_payments "
                "WHERE deploy_hash = :tx AND status != 'failed' LIMIT 1"
            ),
            {"tx": clean_hash},
        ).fetchone()
        return row is not None


def _record_agent_payment(
    deploy_hash: str,
    wallet: str,
    amount_cspr: float,
    amount_motes: int,
    resource: str,
    cost_usd: float,
    url: str,
) -> None:
    """Record an agent payment idempotently."""
    clean_hash = deploy_hash.lower().strip().replace("hash-", "").replace("deploy-", "")
    if sqlalchemy_text is None:
        return

    with get_db_session() as conn:
        trans = conn.begin()
        try:
            conn.execute(
                sqlalchemy_text("""
                    INSERT INTO agent_payments
                        (deploy_hash, wallet_address, amount_cspr, amount_motes,
                         resource, cost_usd, generated_url, status, created_at)
                    VALUES (:tx, :wallet, :amount, :motes, :resource, :usd, :url,
                            'settled', CURRENT_TIMESTAMP)
                    ON CONFLICT (deploy_hash) DO UPDATE
                    SET status = 'settled',
                        generated_url = EXCLUDED.generated_url,
                        wallet_address = EXCLUDED.wallet_address,
                        amount_cspr = EXCLUDED.amount_cspr,
                        amount_motes = EXCLUDED.amount_motes,
                        resource = EXCLUDED.resource,
                        cost_usd = EXCLUDED.cost_usd
                """),
                {
                    "tx": clean_hash,
                    "wallet": wallet.lower().strip(),
                    "amount": amount_cspr,
                    "motes": amount_motes,
                    "resource": resource,
                    "usd": cost_usd,
                    "url": url,
                },
            )
            trans.commit()
        except Exception as e:
            trans.rollback()
            raise e


def claim_agent_payment(
    deploy_hash: str,
    wallet: str,
    amount_cspr: float,
    amount_motes: int,
    resource: str,
    cost_usd: float,
    note: str = "pending",
) -> bool:
    """Atomically reserve a verified payment for ONE request.

    True if this call got the payment (new hash, or a hash previously marked failed);
    False if another request already holds it. Unlike checking _is_payment_used first,
    two simultaneous requests with the same proof cannot both succeed.
    """
    clean_hash = deploy_hash.lower().strip().replace("hash-", "").replace("deploy-", "")
    if sqlalchemy_text is None:
        return True

    with get_db_session() as conn:
        trans = conn.begin()
        try:
            result = conn.execute(
                sqlalchemy_text("""
                    INSERT INTO agent_payments
                        (deploy_hash, wallet_address, amount_cspr, amount_motes,
                         resource, cost_usd, generated_url, status, created_at)
                    VALUES (:tx, :wallet, :amount, :motes, :resource, :usd, :note,
                            'settled', CURRENT_TIMESTAMP)
                    ON CONFLICT (deploy_hash) DO UPDATE
                    SET status = 'settled',
                        generated_url = EXCLUDED.generated_url,
                        wallet_address = EXCLUDED.wallet_address,
                        amount_cspr = EXCLUDED.amount_cspr,
                        amount_motes = EXCLUDED.amount_motes,
                        resource = EXCLUDED.resource,
                        cost_usd = EXCLUDED.cost_usd
                    WHERE agent_payments.status = 'failed'
                """),
                {
                    "tx": clean_hash,
                    "wallet": wallet.lower().strip(),
                    "amount": amount_cspr,
                    "motes": amount_motes,
                    "resource": resource,
                    "usd": cost_usd,
                    "note": note,
                },
            )
            trans.commit()
            return bool(result.rowcount)
        except Exception:
            trans.rollback()
            raise


def mark_agent_payment_failed(deploy_hash: str, reason: str = "") -> bool:
    """Mark a settled agent payment as failed/refundable.

    Called when the generation the agent paid for fails. The deploy hash is
    then no longer considered 'used for a delivered result', so a retry with
    the SAME deploy hash is accepted instead of being rejected as a replay.
    Returns True if a row was updated.
    """
    clean_hash = deploy_hash.lower().strip().replace("hash-", "").replace("deploy-", "")
    if sqlalchemy_text is None or not clean_hash:
        return False

    try:
        with get_db_session() as conn:
            trans = conn.begin()
            try:
                result = conn.execute(
                    sqlalchemy_text("""
                        UPDATE agent_payments
                        SET status = 'failed', generated_url = :reason
                        WHERE deploy_hash = :tx AND status = 'settled'
                    """),
                    {"tx": clean_hash, "reason": f"failed: {reason[:500]}"},
                )
                trans.commit()
                return bool(result.rowcount)
            except Exception as e:
                trans.rollback()
                raise e
    except Exception as e:
        print(f"⚠️ Could not mark agent payment {clean_hash[:12]}... as failed: {e}")
        return False


# ---------------------------------------------------------------------------
# Main settle function
# ---------------------------------------------------------------------------
async def settle_agent_payment(
    deploy_json: Dict[str, Any],
    wallet: str,
    resource: str,
    price_usd: Optional[float] = None,
    expected_payer: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Verify a native CSPR transfer on mainnet and return settlement metadata.

    price_usd must match the price shown in the challenge for dynamic-priced
    resources (e.g. video). expected_payer, when given, must be the public key
    that signed the transfer on-chain: a payment made by someone else (visible
    on the chain) cannot be claimed. Raises ValueError with a human-readable
    message if validation fails.
    """
    if not deploy_json or not wallet or not resource:
        raise ValueError("Missing deployJson, wallet, or resource")

    wallet = wallet.lower().strip()

    actual_deploy = deploy_json.get("deploy", deploy_json)

    # 1. Chain check
    chain_name = actual_deploy.get("header", {}).get("chain_name")
    if chain_name != AGENT_CHAIN_NAME:
        raise ValueError(f"Invalid chain: expected {AGENT_CHAIN_NAME}, got {chain_name}")

    # 2. Deploy hash & idempotency
    deploy_hash = _extract_deploy_hash(actual_deploy)
    if not deploy_hash:
        raise ValueError("Could not extract deploy hash")

    clean_hash = deploy_hash.replace("hash-", "").replace("deploy-", "")
    if _is_payment_used(clean_hash):
        raise ValueError("Deploy hash already used")

    # 3. Expected amount
    required_cspr = get_price_cspr(resource, price_usd)
    required_motes = int(Decimal(str(required_cspr)) * Decimal("1_000_000_000"))

    # 4. Verify on-chain with polling (max ~75s)
    exec_result = None
    result: Dict[str, Any] | None = None
    for attempt in range(1, 26):
        try:
            result = await _rpc_call("info_get_deploy", {"deploy_hash": clean_hash})
            er = _extract_execution_result(result)
            if isinstance(er, dict):
                exec_result = er
                break
        except Exception as fetch_err:
            print(f"⏳ Agent payment verify attempt {attempt}: {fetch_err}")
        await asyncio.sleep(3)

    if not isinstance(exec_result, dict):
        raise ValueError("Deploy not yet executed on-chain. Retry later.")

    # 5. Execution success check
    error_message = None
    v2 = exec_result.get("Version2")
    if isinstance(v2, dict):
        error_message = v2.get("error_message")
    elif "Failure" in exec_result:
        error_message = exec_result["Failure"].get("error_message", "Unknown error")

    if error_message:
        raise ValueError(f"Payment failed on-chain: {error_message}")

    # 6. Validate transfer amount & recipient
    deploy_from_chain = None
    if isinstance(result, dict):
        deploy_from_chain = result.get("deploy")

    if not deploy_from_chain:
        raise ValueError("Could not fetch deploy details from chain")

    payer = str((deploy_from_chain.get("header") or {}).get("account", "")).lower().strip()
    if expected_payer is not None and payer != expected_payer.lower().strip():
        raise ValueError("The payment was not made by the wallet creating the token")

    amount_motes = _extract_transfer_amount(deploy_from_chain)
    if amount_motes is None:
        raise ValueError("Could not extract transfer amount from deploy")

    if amount_motes < required_motes:
        raise ValueError(
            f"Insufficient payment: sent {amount_motes} motes, "
            f"required {required_motes} motes"
        )

    target = _extract_transfer_target(deploy_from_chain)
    if not target:
        raise ValueError("Could not extract transfer target from deploy")

    # Target can be public key hex or account hash; compare both forms.
    treasury_forms = {TREASURY_WALLET}
    if target not in treasury_forms:
        # Allow account-hash- target matching the treasury account-hash if we could derive it.
        # For mainnet we currently require the exact treasury public key as target.
        raise ValueError(f"Invalid recipient: expected treasury wallet, got {target}")

    cost_usd = price_usd if price_usd is not None else get_resource_price(resource)
    return {
        "deploy_hash": clean_hash,
        "amount_motes": amount_motes,
        "amount_cspr": amount_motes / 1e9,
        "required_cspr": required_cspr,
        "cost_usd": cost_usd,
        "wallet": wallet,
        "payer": payer,
        "resource": resource,
    }
