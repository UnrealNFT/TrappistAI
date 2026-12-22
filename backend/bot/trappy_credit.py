"""Trappy Credit — the Trappy agent loop running inside @TrappistAI_bot, paid with credits (not x402).

Same agent, same flow, same logs as Trappy x402 — only the payment mode changes.
Uses Agent + CreditToolbox + Memory from the trappy/ package, with a CreditClient
that pays with tokens (credits) instead of x402 (CSPR).
"""

import json
import logging
import os
import sys
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

# Add parent dir to path so we can import trappy modules
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from trappy.agent import Agent, SYSTEM_PROMPT as X402_SYSTEM_PROMPT
from trappy.brain import LLM
from trappy.config import Settings
from trappy.memory import Memory
from trappy.token_flow import TrustedPrograms
from credit_client import CreditClient
from credit_toolbox import CreditToolbox, CREDIT_TOOLS
from telegram_chat import TelegramChat

# System prompt for credits mode — same as x402 but "credits" instead of "x402/CSPR"
_DEFAULT_SYSTEM_PROMPT = X402_SYSTEM_PROMPT.replace(
    "You pay for everything yourself with x402 (CSPR), no account needed.",
    "You pay for everything with your trappist.land credits (no CSPR needed).",
).replace(
    "Everything I do is paid from your wallet with x402.",
    "Everything I do is paid with your trappist.land credits.",
)

SYSTEM_PROMPT = os.getenv("TRAPPY_SYSTEM_PROMPT") or _DEFAULT_SYSTEM_PROMPT

BACKEND_API = os.getenv("BACKEND_API_URL", os.getenv("TRAPPIST_API", "https://trappistai-backend.onrender.com"))

# Shared HTTP client (reused across all calls for connection pooling)
_http: httpx.AsyncClient | None = None


def _get_http() -> httpx.AsyncClient:
    global _http
    if _http is None or _http.is_closed:
        _http = httpx.AsyncClient(timeout=180)
    return _http


# Per-chat toolbox instances (so assets, sites, pending state persist across messages)
_toolboxes: dict[int, CreditToolbox] = {}
# Per-chat agent instances (so memory persists)
_agents: dict[int, Agent] = {}
# Per-chat memory instances
_memories: dict[int, Memory] = {}


def _build_settings(wallet: str) -> Settings:
    """Build Settings for credits mode (no Casper private key)."""
    return Settings(
        telegram_token="",
        allowed_user_ids=frozenset(),
        trappist_api=BACKEND_API,
        casper_private_key="",
        casper_key_algorithm=None,
        llm_api_key=os.getenv("OPENROUTER_API_KEY", ""),
        llm_base_url=os.getenv("LLM_BASE_URL", "https://openrouter.ai/api/v1"),
        llm_model=os.getenv("LLM_MODEL", ""),
        network="mainnet",
        auto_pay_usd=0.05,
        max_x402_usd=1.0,
        data_dir=Path(os.getenv("TRAPPY_CREDIT_DATA_DIR", "/tmp/trappy_credit")),
        netlify_token=os.getenv("NETLIFY_TOKEN", ""),
        cspr_cloud_key=os.getenv("CSPR_CLOUD_KEY", ""),
    )


# Per-chat network state (persisted on disk like x402)
_network_state: dict[int, str] = {}


def _network_of(chat_id: int) -> str:
    return _network_state.get(chat_id, "mainnet")


def _set_network(chat_id: int, network: str) -> None:
    _network_state[chat_id] = network


# Exposed for casper_handlers.py (regenerate button reads logo_prompt from assets)
# This is a compatibility shim — the real assets live in the toolbox.
_user_assets: dict[int, dict] = {}


def _sync_assets(chat_id: int) -> None:
    """Sync _user_assets from the toolbox so casper_handlers can read them."""
    toolbox = _toolboxes.get(chat_id)
    if toolbox:
        _user_assets[chat_id] = toolbox.assets.get(chat_id, {})


async def run_trappy_credit(user_id: int, prompt: str, bot, chat_id: int, wallet: str = "") -> str:
    """Run the Trappy agent loop with all tools (free + paid via credits). Returns the final answer.

    Same flow as Trappy x402: Agent + Toolbox + Memory, with a CreditClient that pays
    with tokens instead of x402.
    """
    if not wallet:
        return "❌ No wallet linked. Go to trappist.land/profile to link your Telegram."

    settings = _build_settings(wallet)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    http = _get_http()

    # Get or create the per-chat toolbox
    if chat_id not in _toolboxes:
        client = CreditClient(BACKEND_API, wallet, http)
        trust = TrustedPrograms(settings.data_dir / "trusted_programs.json")
        llm = LLM(settings, http)
        _toolboxes[chat_id] = CreditToolbox(
            settings, client, trust, _network_of, llm=llm,
            network_setter=_set_network, user_wallet=wallet,
        )
        _memories[chat_id] = Memory(settings.data_dir / "memory", SYSTEM_PROMPT)
        _agents[chat_id] = Agent(
            llm, _toolboxes[chat_id], _memories[chat_id],
            tools=CREDIT_TOOLS,
        )

    toolbox = _toolboxes[chat_id]
    agent = _agents[chat_id]
    # Update the wallet in case it changed
    toolbox.user_wallet = wallet
    toolbox.client.wallet = wallet  # type: ignore[attr-defined]

    chat = TelegramChat(bot, chat_id)
    answer = await agent.handle(prompt, chat_id=chat_id, user_id=user_id, chat=chat)
    _sync_assets(chat_id)
    return answer


def reset_conversation(user_id: int):
    """Clear conversation memory for a user (same as x402 /reset)."""
    # Clear the memory file
    if user_id in _memories:
        _memories[user_id].reset(user_id)
    # Clear the toolbox assets and sites
    if user_id in _toolboxes:
        toolbox = _toolboxes[user_id]
        toolbox.assets.pop(user_id, None)
        toolbox._save_assets()
        toolbox.active_jobs.pop(user_id, None)
        import shutil
        shutil.rmtree(toolbox.sites._dir(user_id), ignore_errors=True)
    _user_assets.pop(user_id, None)


async def on_credit_callback(update, context) -> None:
    """Handle callback buttons from Trappy Credit (logo_ok, logo_regen, site_ok, site_regen, site_pub, no).

    Same logic as TrappyBot.button in trappy/bot.py, but using the per-chat toolbox.
    """
    from telegram import Update
    query = update.callback_query
    await query.answer()
    action, _, value = (query.data or "").partition(":")
    chat_id, user_id = update.effective_chat.id, update.effective_user.id
    chat = TelegramChat(context.bot, chat_id)

    toolbox = _toolboxes.get(chat_id)
    if toolbox is None:
        await chat.say("This action is no longer valid.")
        return
    agent = _agents.get(chat_id)

    if action == "no":
        toolbox.cancel(value, user_id)
        await query.edit_message_reply_markup(reply_markup=None)
        await chat.say("Cancelled.")
    elif action == "logo_ok":
        logo = toolbox.consume_pending_logo(value, user_id)
        if logo:
            await query.edit_message_reply_markup(reply_markup=None)
            if agent:
                agent.remember(chat_id, f"The user approved the logo: {logo.url}")
            await chat.say(f"✅ Logo approved: {logo.url}")
        else:
            await chat.say("This logo approval is no longer valid.")
    elif action == "logo_regen":
        logo = toolbox.get_pending_logo(value, user_id)
        if logo:
            await query.edit_message_reply_markup(reply_markup=None)
            await chat.say("🔄 Regenerating the logo...")
            result = await toolbox.run(
                "generate_image", {"prompt": logo.prompt}, chat_id=chat_id, user_id=user_id, chat=chat
            )
            if "error" in result:
                await chat.say(f"Could not regenerate: {result['error']}")
        else:
            await chat.say("This logo approval is no longer valid.")
    elif action == "site_ok":
        await query.edit_message_reply_markup(reply_markup=None)
        if agent:
            agent.remember(chat_id, "The user approved the website.")
        await chat.say("✅ Website approved! Say 'publie' to put it online, or ask me to change anything.")
    elif action == "site_regen":
        await query.edit_message_reply_markup(reply_markup=None)
        await chat.say("🔄 Regenerating the website...")
        result = await toolbox.run(
            "write_website", {"instructions": "Redesign the website with a fresh look", "modify": True},
            chat_id=chat_id, user_id=user_id, chat=chat,
        )
        if "error" in result:
            await chat.say(f"Could not regenerate: {result['error']}")
    elif action == "site_pub":
        await query.edit_message_reply_markup(reply_markup=None)
        await chat.say("🚀 Publishing...")
        result = await toolbox.run(
            "publish_website", {}, chat_id=chat_id, user_id=user_id, chat=chat,
        )
        if "error" in result:
            await chat.say(f"Could not publish: {result['error']}")
    _sync_assets(chat_id)
