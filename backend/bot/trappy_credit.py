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
from credit_toolbox import CreditToolbox, CREDIT_TOOLS, WEBSITE_PRICE_USD
from telegram_chat import TelegramChat

# System prompt for credits mode — derive from x402 prompt, replacing x402/CSPR mentions
_x402_prompt = os.getenv("TRAPPY_SYSTEM_PROMPT", "")
if _x402_prompt:
    # Derive credits prompt from the x402 one (replace x402/CSPR mentions)
    SYSTEM_PROMPT = _x402_prompt.replace(
        "You pay for everything yourself with x402 (CSPR), no account needed.",
        "You pay for everything with your trappist.land credits (no CSPR needed).",
    ).replace(
        "Everything I do is paid from your wallet with x402.",
        "Everything I do is paid with your trappist.land credits.",
    ).replace(
        "via x402 (CSPR micropayments)",
        "via trappist.land credits (USD)",
    ).replace(
        "x402 payment infrastructure and AI agent tools",
        "AI agent tools",
    )
else:
    # No TRAPPY_SYSTEM_PROMPT set — use the default (already credits-flavoured)
    SYSTEM_PROMPT = X402_SYSTEM_PROMPT.replace(
        "You pay for everything yourself with x402 (CSPR), no account needed.",
        "You pay for everything with your trappist.land credits (no CSPR needed).",
    ).replace(
        "Everything I do is paid from your wallet with x402.",
        "Everything I do is paid with your trappist.land credits.",
    )

SYSTEM_PROMPT = SYSTEM_PROMPT.replace(
    "(a simple static page, free)",
    f"(a simple static page, ${WEBSITE_PRICE_USD:g} from the user's credits)",
)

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
    try:
        answer = await agent.handle(prompt, chat_id=chat_id, user_id=user_id, chat=chat)
    finally:
        await chat.clear_status()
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
    elif action == "ses":
        await _session_button(update, context, chat, toolbox, agent)
    _sync_assets(chat_id)


# ---------------------------------------------------------------------------
# Session commands (/save, /load, /sessions) — same as Trappy x402
# ---------------------------------------------------------------------------

def _sessions_dir() -> Path:
    settings = _build_settings("")
    d = settings.data_dir / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


async def cmd_save_session(update, context) -> None:
    """Save the current Trappy Credit conversation to a named session."""
    name = " ".join(context.args or []).strip()
    if not name:
        await update.message.reply_text("Usage: /save <name> — saves the current conversation")
        return
    safe = "".join(c for c in name if c.isalnum() or c in "-_ ")[:50].strip().replace(" ", "_")
    if not safe:
        await update.message.reply_text("Invalid name. Use letters, numbers, - or _")
        return
    chat_id = update.effective_chat.id
    memory = _memories.get(chat_id)
    if memory is None:
        await update.message.reply_text("No active Trappy conversation to save. Send a message first.")
        return
    import json as _json
    src = memory._path(chat_id)
    if not src.exists():
        await update.message.reply_text("Nothing to save — the conversation is empty.")
        return
    data = _json.loads(src.read_text(encoding="utf-8"))
    toolbox = _toolboxes.get(chat_id)
    if toolbox:
        assets = toolbox.get_assets(chat_id)
        if assets:
            data["assets"] = assets
    dst = _sessions_dir() / f"{safe}.json"
    dst.write_text(_json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    asset_count = len(data.get("assets", {}))
    await update.message.reply_text(
        f"✅ Session saved as '{safe}' ({asset_count} assets). Use /load {safe} to restore it."
    )


async def cmd_load_session(update, context) -> None:
    """Load a saved Trappy Credit session by name."""
    name = " ".join(context.args or []).strip()
    if not name:
        await update.message.reply_text("Usage: /load <name> — loads a saved conversation")
        return
    safe = "".join(c for c in name if c.isalnum() or c in "-_ ")[:50].strip().replace(" ", "_")
    src = _sessions_dir() / f"{safe}.json"
    if not src.exists():
        await update.message.reply_text(f"❌ Session '{safe}' not found. Use /sessions to list saved conversations.")
        return
    chat_id = update.effective_chat.id
    import json as _json
    data = _json.loads(src.read_text(encoding="utf-8"))
    assets = data.pop("assets", {})
    # Restore assets into the toolbox
    toolbox = _toolboxes.get(chat_id)
    if toolbox and assets:
        toolbox.assets[chat_id] = assets
        toolbox._save_assets()
    # Restore conversation into memory
    memory = _memories.get(chat_id)
    if memory:
        mem_path = memory._path(chat_id)
        mem_path.parent.mkdir(parents=True, exist_ok=True)
        mem_path.write_text(_json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    asset_count = len(assets)
    await update.message.reply_text(
        f"✅ Session '{safe}' loaded. History restored.\n"
        f"📦 Assets restored: {asset_count}"
    )


async def cmd_list_sessions(update, context) -> None:
    """List all saved Trappy Credit sessions."""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    sessions_dir = _sessions_dir()
    files = sorted(sessions_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True) if sessions_dir.exists() else []
    keyboard = []
    keyboard.append([InlineKeyboardButton("🆕 New session", callback_data="ses:new")])
    keyboard.append([InlineKeyboardButton("💾 Save current session", callback_data="ses:save")])
    if files:
        for f in files[:10]:
            size_kb = f.stat().st_size / 1024
            keyboard.append([
                InlineKeyboardButton(f"📂 {f.stem} ({size_kb:.0f} KB)", callback_data=f"ses:load:{f.stem}"),
                InlineKeyboardButton("🗑️", callback_data=f"ses:del:{f.stem}"),
            ])
    keyboard.append([InlineKeyboardButton("❌ Close", callback_data="ses:close")])
    text = "📂 *Session Dashboard*\n\n"
    if files:
        text += f"{len(files)} saved session(s). Tap to load, 🗑️ to delete."
    else:
        text += "No saved sessions yet. Tap 💾 to save the current one."
    await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")


async def _session_button(update, context, chat, toolbox, agent) -> None:
    """Handle session dashboard button callbacks (ses:save, ses:load, ses:del, ses:new, ses:close)."""
    query = update.callback_query
    data = query.data or ""
    parts = data.split(":", 2)
    action = parts[1] if len(parts) > 1 else ""
    name = parts[2] if len(parts) > 2 else ""
    chat_id = update.effective_chat.id

    if action == "close":
        await query.edit_message_reply_markup(reply_markup=None)
        await query.answer("Closed")
    elif action == "new":
        # Reset the conversation
        reset_conversation(chat_id)
        await query.edit_message_text("🆕 New session started. Send me a message.")
    elif action == "save":
        # Save with a default name
        import time as _t
        safe = f"session_{int(_t.time())}"
        memory = _memories.get(chat_id)
        if memory:
            import json as _json
            src = memory._path(chat_id)
            if src.exists():
                data = _json.loads(src.read_text(encoding="utf-8"))
                if toolbox:
                    assets = toolbox.get_assets(chat_id)
                    if assets:
                        data["assets"] = assets
                dst = _sessions_dir() / f"{safe}.json"
                dst.write_text(_json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
                await query.edit_message_text(f"✅ Session saved as '{safe}'.")
                return
        await query.edit_message_text("Nothing to save — the conversation is empty.")
    elif action == "load":
        src = _sessions_dir() / f"{name}.json"
        if not src.exists():
            await query.answer("Session not found")
            return
        import json as _json
        data = _json.loads(src.read_text(encoding="utf-8"))
        assets = data.pop("assets", {})
        if toolbox and assets:
            toolbox.assets[chat_id] = assets
            toolbox._save_assets()
        memory = _memories.get(chat_id)
        if memory:
            mem_path = memory._path(chat_id)
            mem_path.parent.mkdir(parents=True, exist_ok=True)
            mem_path.write_text(_json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        await query.edit_message_text(f"✅ Session '{name}' loaded. History restored.")
    elif action == "del":
        src = _sessions_dir() / f"{name}.json"
        if src.exists():
            src.unlink()
        await query.answer(f"Deleted '{name}'")
        # Refresh the list
        await cmd_list_sessions.__wrapped__(update, context) if hasattr(cmd_list_sessions, '__wrapped__') else None
