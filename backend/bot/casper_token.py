"""
Casper Token Creation Module - Extracted from APPBOT
Handles the full token creation workflow with Ghostminter API
"""

import html
import logging
import os
from decimal import Decimal, InvalidOperation

import httpx
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# Config
GHOSTMINTER_NETWORKS = {
    "testnet": {"label": "Testnet", "api": "https://ghostminter-api.dev.make.services/api"},
    "mainnet": {"label": "Mainnet", "api": "https://api.ghostminter.com/api"},
}
DEFAULT_NETWORK = os.getenv("DEFAULT_NETWORK", "testnet").lower()
if DEFAULT_NETWORK not in GHOSTMINTER_NETWORKS:
    DEFAULT_NETWORK = "testnet"

MOTES_PER_CSPR = 1_000_000_000
MIN_NAME = 3
MIN_SYMBOL = 3
MAX_SYMBOL = 8
MIN_DESCRIPTION = 10
MAX_DESCRIPTION = 280
GRADUATION_THRESHOLD_CSPR = Decimal(os.getenv("GRADUATION_THRESHOLD_CSPR", "100000"))
MIN_INITIAL_BUY_CSPR = Decimal(1000)

# Conversation states for token creation
TOKEN_NETWORK, TOKEN_NAME, TOKEN_SYMBOL, TOKEN_DESCRIPTION, TOKEN_LINK, TOKEN_LOGO, TOKEN_BUY = range(7)


def esc(value) -> str:
    """Escape HTML special characters"""
    return html.escape(str(value))


def parse_cspr(text: str) -> Decimal | None:
    """Parse CSPR amount from user text"""
    try:
        value = Decimal(text.strip().replace(",", ".").replace(" ", ""))
    except InvalidOperation:
        return None
    return value if value.is_finite() and value == value.quantize(Decimal("0.000000001")) else None


def to_motes(cspr: Decimal) -> str:
    """Convert CSPR to motes (smallest unit)"""
    return str(int(cspr * MOTES_PER_CSPR))


async def fetch_mint_fee_cspr(network: str) -> Decimal:
    """Read the Ghostminter mint fee in CSPR (falls back to 300)"""
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(f"{GHOSTMINTER_NETWORKS[network]['api']}/config")
            response.raise_for_status()
            return Decimal(response.json()["fees"]["mint"]) / MOTES_PER_CSPR
    except Exception as e:
        logger.warning(f"Could not read mint fee, using 300 CSPR: {e}")
        return Decimal(300)


async def upload_logo(network: str, data: bytes) -> str | None:
    """Upload a logo image to Ghostminter and return its hosted URL"""
    try:
        api_url = GHOSTMINTER_NETWORKS[network]["api"]
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(
                f"{api_url}/create/upload-icon",
                files={"file": ("logo.jpg", data, "image/jpeg")},
            )
            response.raise_for_status()
            return response.json()["location"]
    except Exception as e:
        logger.error(f"Logo upload failed: {e}")
        return None


async def get_token_details(network: str, token_id: str) -> dict | None:
    """Fetch token details from Ghostminter API"""
    try:
        api_url = GHOSTMINTER_NETWORKS[network]["api"]
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(f"{api_url}/tokens/{token_id}")
            response.raise_for_status()
            return response.json()
    except Exception as e:
        logger.error(f"Failed to get token details: {e}")
        return None


async def build_token_transaction(
    network: str,
    name: str,
    symbol: str,
    description: str,
    logo_url: str,
    holder_account: str,
    initial_supply: Decimal,
) -> dict | None:
    """Build token creation transaction via Ghostminter API"""
    try:
        api_url = GHOSTMINTER_NETWORKS[network]["api"]
        payload = {
            "name": name,
            "symbol": symbol,
            "decimals": 9,
            "description": description,
            "logo_url": logo_url,
            "holder_account": holder_account,
            "initial_supply": to_motes(initial_supply),
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                f"{api_url}/tokens/build",
                json=payload,
                headers={"Content-Type": "application/json"},
            )
            response.raise_for_status()
            return response.json()
    except Exception as e:
        logger.error(f"Failed to build transaction: {e}")
        return None


async def submit_signed_transaction(
    network: str,
    transaction_json: str,
    signature_hex: str,
    public_key_hex: str,
) -> dict | None:
    """Submit signed transaction to Ghostminter API"""
    try:
        api_url = GHOSTMINTER_NETWORKS[network]["api"]
        payload = {
            "transaction": transaction_json,
            "signature": signature_hex,
            "public_key": public_key_hex,
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                f"{api_url}/tokens/submit",
                json=payload,
                headers={"Content-Type": "application/json"},
            )
            response.raise_for_status()
            return response.json()
    except Exception as e:
        logger.error(f"Failed to submit transaction: {e}")
        return None


def validate_token_input(name: str, symbol: str, description: str, link: str) -> str | None:
    """Validate token creation inputs. Returns error message or None if valid."""
    if len(name) < MIN_NAME:
        return f"❌ Name must be at least {MIN_NAME} characters"
    if len(symbol) < MIN_SYMBOL or len(symbol) > MAX_SYMBOL:
        return f"❌ Symbol must be {MIN_SYMBOL}-{MAX_SYMBOL} characters"
    if not symbol.isalnum():
        return "❌ Symbol must be alphanumeric"
    if len(description) < MIN_DESCRIPTION:
        return f"❌ Description must be at least {MIN_DESCRIPTION} characters"
    if link and not (link.startswith("http://") or link.startswith("https://")):
        return "❌ Invalid URL (must start with http:// or https://)"
    return None


def get_network_name(network: str) -> str:
    """Get display name for network"""
    return GHOSTMINTER_NETWORKS.get(network, {}).get("label", network)
