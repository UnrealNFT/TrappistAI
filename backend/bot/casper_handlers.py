"""
Casper token creation flow for the TrappistAI bot (/createtoken, /network).
Same guided flow as the APPBOT bot: NAME -> SYMBOL -> DESCRIPTION -> LINK -> LOGO (photo) -> INITIAL BUY -> review,
then the token is signed and created in the mini app.
"""

import json
import logging
import os
import time
import urllib.parse

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, WebAppInfo
from telegram.constants import ParseMode
from telegram.ext import ContextTypes, ConversationHandler

from casper_token import (
    TOKEN_NAME, TOKEN_SYMBOL, TOKEN_DESCRIPTION, TOKEN_LINK, TOKEN_LOGO, TOKEN_BUY,
    GHOSTMINTER_NETWORKS, DEFAULT_NETWORK, esc, parse_cspr, to_motes, upload_logo, fetch_mint_fee_cspr,
    MIN_NAME, MIN_SYMBOL, MAX_SYMBOL, MIN_DESCRIPTION, MAX_DESCRIPTION,
    GRADUATION_THRESHOLD_CSPR, MIN_INITIAL_BUY_CSPR,
)

logger = logging.getLogger(__name__)

WEBAPP_URL = os.getenv("WEBAPP_URL", "https://appbot.netlify.app")


def is_skip(update: Update) -> bool:
    return (update.message.text or "").strip().lower().startswith("/skip")


def get_network(context: ContextTypes.DEFAULT_TYPE) -> str:
    return context.user_data.get("network", DEFAULT_NETWORK)


async def cmd_network(update: Update, context: ContextTypes.DEFAULT_TYPE):
    current = get_network(context)
    buttons = [
        InlineKeyboardButton(("✅ " if key == current else "") + info["label"], callback_data=f"net:{key}")
        for key, info in GHOSTMINTER_NETWORKS.items()
    ]
    await update.message.reply_text(
        f"🌐 Current network: <b>{GHOSTMINTER_NETWORKS[current]['label']}</b>\n\nChoose where your tokens are created:",
        reply_markup=InlineKeyboardMarkup([buttons]),
        parse_mode=ParseMode.HTML,
    )


async def on_network_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    key = query.data.split(":", 1)[1]
    if key not in GHOSTMINTER_NETWORKS:
        await query.answer()
        return
    context.user_data["network"] = key
    await query.answer()
    warning = "\n\n⚠️ Mainnet uses <b>real CSPR</b>." if key == "mainnet" else ""
    await query.edit_message_text(
        f"✅ Network: <b>{GHOSTMINTER_NETWORKS[key]['label']}</b>. Use /createtoken to start.{warning}",
        parse_mode=ParseMode.HTML,
    )


# ---------------------------------------------------------------------------
# /llm — choose your AI agent (Trappy Free or Trappy)
# ---------------------------------------------------------------------------

LLM_AGENTS = {
    "free": {
        "label": "🆓 Trappy Free",
        "desc": "Free chat with Groq (gpt-oss-120b). Uses your credits. Already available here.",
        "url": None,  # stays on this bot
    },
    "trappy": {
        "label": "🤖 Trappy",
        "desc": "Full agent: images, music, video, 3D, tokens. Pays with CSPR (x402). @GPTInu_Bot",
        "url": "https://t.me/GPTInu_Bot",
    },
}


async def cmd_llm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show a menu to choose between Trappy Free and Trappy."""
    current = context.user_data.get("llm_agent", "free")
    buttons = []
    for key, info in LLM_AGENTS.items():
        label = ("✅ " if key == current else "") + info["label"]
        buttons.append(InlineKeyboardButton(label, callback_data=f"llm:{key}"))
    await update.message.reply_text(
        "🤖 <b>Choose your AI agent</b>\n\n"
        "🆓 <b>Trappy Free</b> — Free chat here, uses your credits (Groq)\n"
        "🤖 <b>Trappy</b> — Full agent @GPTInu_Bot (images, music, video, 3D, tokens) — CSPR/x402",
        reply_markup=InlineKeyboardMarkup([buttons]),
        parse_mode=ParseMode.HTML,
    )


async def on_llm_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle the agent choice from the /llm menu."""
    query = update.callback_query
    key = query.data.split(":", 1)[1]
    if key not in LLM_AGENTS:
        await query.answer()
        return
    info = LLM_AGENTS[key]
    context.user_data["llm_agent"] = key
    await query.answer()
    if key == "free":
        await query.edit_message_text(
            f"✅ Agent: <b>{info['label']}</b>\n\nYou're already here! Just send me a message and I'll reply. "
            "Free chat powered by Groq. Uses your trappist.land credits.",
            parse_mode=ParseMode.HTML,
        )
    elif key == "trappy":
        await query.edit_message_text(
            f"✅ Agent: <b>{info['label']}</b>\n\n"
            "Trappy is now active! Send me a message and I'll reply with GLM 5.3 Flash. "
            "Each call costs $0.005 from your trappist.land credits.\n\n"
            f"👉 For the full agent (images, music, video, 3D, tokens with CSPR/x402), go to "
            f"<a href=\"{info['url']}\">@GPTInu_Bot</a>",
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )


async def on_lite_img_ok(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle Approve button for Trappy Credit generated image."""
    query = update.callback_query
    chat_id = int(query.data.split(":", 1)[1])
    await query.edit_message_reply_markup(reply_markup=None)
    await query.answer("✅ Image approved!")


async def on_lite_img_regen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle Regenerate button for Trappy Credit generated image."""
    from trappy_credit import run_trappy_credit
    query = update.callback_query
    chat_id = int(query.data.split(":", 1)[1])
    await query.edit_message_reply_markup(reply_markup=None)
    await query.answer("🔄 Regenerating...")
    # Re-run the image generation with the same prompt
    if run_trappy_credit is not None:
        assets = _get_lite_assets(chat_id)
        prompt = assets.get("logo_prompt", "a logo")
        wallet = ""
        if USE_POSTGRES:
            wallet = get_wallet_by_telegram_id_pg(update.effective_user.id) or ""
        await run_trappy_credit(chat_id, f"Regenerate this image: {prompt}", context.bot, chat_id, wallet)


def _get_lite_assets(chat_id: int) -> dict:
    """Get Trappy Credit assets for a chat."""
    from trappy_credit import _user_assets
    return _user_assets.get(chat_id, {})


async def cmd_createtoken(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["form"] = {}
    await update.message.reply_text(
        f"✨ <b>Create your token</b> ({GHOSTMINTER_NETWORKS[get_network(context)]['label']}, change with /network)\n\n"
        "<b>1/6</b> Token NAME? (min 3 characters)",
        parse_mode=ParseMode.HTML,
    )
    return TOKEN_NAME


async def on_token_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    if len(name) < MIN_NAME:
        await update.message.reply_text("❌ The name needs at least 3 characters. Try again:")
        return TOKEN_NAME
    context.user_data["form"]["name"] = name
    await update.message.reply_text(
        f"✅ Name: <b>{esc(name)}</b>\n\n<b>2/6</b> SYMBOL? (3 to 8 characters, e.g. PEPE)",
        parse_mode=ParseMode.HTML,
    )
    return TOKEN_SYMBOL


async def on_token_symbol(update: Update, context: ContextTypes.DEFAULT_TYPE):
    symbol = update.message.text.strip().upper()
    if not MIN_SYMBOL <= len(symbol) <= MAX_SYMBOL:
        await update.message.reply_text("❌ The symbol must be 3 to 8 characters. Try again:")
        return TOKEN_SYMBOL
    context.user_data["form"]["symbol"] = symbol
    await update.message.reply_text(
        f"✅ Symbol: <b>{esc(symbol)}</b>\n\n<b>3/6</b> DESCRIPTION? (10 to {MAX_DESCRIPTION} characters)",
        parse_mode=ParseMode.HTML,
    )
    return TOKEN_DESCRIPTION


async def on_token_description(update: Update, context: ContextTypes.DEFAULT_TYPE):
    description = update.message.text.strip()
    if not MIN_DESCRIPTION <= len(description) <= MAX_DESCRIPTION:
        await update.message.reply_text(f"❌ The description must be 10 to {MAX_DESCRIPTION} characters. Try again:")
        return TOKEN_DESCRIPTION
    context.user_data["form"]["description"] = description
    await update.message.reply_text(
        "✅ Description saved.\n\n<b>4/6</b> Project LINK (website or Telegram group, starting with https://)\n"
        "Or /skip to use this bot's link.",
        parse_mode=ParseMode.HTML,
    )
    return TOKEN_LINK


async def on_token_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if is_skip(update):
        link = f"https://t.me/{context.bot.username}"
    else:
        link = update.message.text.strip()
        if not link.lower().startswith(("http://", "https://")) or " " in link:
            await update.message.reply_text("❌ The link must start with https:// and contain no spaces. Try again, or /skip:")
            return TOKEN_LINK
    context.user_data["form"]["projectUri"] = link
    await update.message.reply_text(
        "✅ Link saved.\n\n<b>5/6</b> LOGO: send a picture from your gallery (required).",
        parse_mode=ParseMode.HTML,
    )
    return TOKEN_LOGO


async def on_token_logo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.photo:
        await update.message.reply_text("📷 Please send your logo as a photo.")
        return TOKEN_LOGO

    photo = await update.message.photo[-1].get_file()
    data = bytes(await photo.download_as_bytearray())
    icon_uri = await upload_logo(get_network(context), data)
    if not icon_uri:
        await update.message.reply_text("❌ Could not upload your logo. Send it again:")
        return TOKEN_LOGO
    context.user_data["form"]["iconUri"] = icon_uri

    await update.message.reply_text(
        "✅ Logo uploaded.\n\n"
        "<b>6/6</b> INITIAL BUY in CSPR: you buy your own token first, before anyone else, and receive the tokens.\n"
        f"Minimum <b>1,000</b>, maximum {GRADUATION_THRESHOLD_CSPR - 1:,.0f}. Send a number, or /skip for 1,000.\n\n"
        f"The token graduates to CSPR.trade once it has raised {GRADUATION_THRESHOLD_CSPR:,.0f} CSPR.",
        parse_mode=ParseMode.HTML,
    )
    return TOKEN_BUY


async def on_token_buy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    form = context.user_data["form"]
    threshold = GRADUATION_THRESHOLD_CSPR
    buy = MIN_INITIAL_BUY_CSPR if is_skip(update) else parse_cspr(update.message.text)
    if buy is None or buy < MIN_INITIAL_BUY_CSPR or buy >= threshold:
        await update.message.reply_text(f"❌ Send a number from 1,000 to {threshold - 1:,.0f}, or /skip for 1,000:")
        return TOKEN_BUY

    network = get_network(context)
    fee = await fetch_mint_fee_cspr(network)
    tx_data = json.dumps(
        {
            "name": form["name"],
            "symbol": form["symbol"],
            "description": form["description"],
            "projectUri": form["projectUri"],
            "iconUri": form["iconUri"],
            "graduationThreshold": to_motes(threshold),
            "initialCreatorPurchase": to_motes(buy),
        },
        separators=(",", ":"),
    )
    # Unique path per request: Telegram reuses an open mini app when the URL looks the same
    webapp_url = (
        f"{WEBAPP_URL.rstrip('/')}/t{time.time_ns()}?tx_data={urllib.parse.quote(tx_data)}&net={network}"
    )

    await update.message.reply_text(
        "📋 <b>Review your token</b>\n\n"
        f"• <b>Network:</b> {GHOSTMINTER_NETWORKS[network]['label']}\n"
        f"• <b>Name:</b> {esc(form['name'])}\n"
        f"• <b>Symbol:</b> {esc(form['symbol'])}\n"
        f"• <b>Description:</b> {esc(form['description'])}\n"
        f"• <b>Link:</b> {esc(form['projectUri'])}\n"
        "• <b>Supply:</b> 1,000,000,000 (fixed, 9 decimals)\n"
        f"• <b>Graduation target:</b> {threshold:,.0f} CSPR\n"
        f"• <b>Initial buy:</b> {buy:,.0f} CSPR (you receive the tokens)\n"
        f"• <b>Network fee:</b> about {fee:,.0f} CSPR\n\n"
        "You need the initial buy plus the network fee in your wallet."
        + ("\n\n⚠️ <b>Mainnet: this spends real CSPR.</b>" if network == "mainnet" else ""),
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🚀 Sign & Create", web_app=WebAppInfo(url=webapp_url))]]
        ),
        parse_mode=ParseMode.HTML,
    )
    return ConversationHandler.END


async def on_token_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop("form", None)
    await update.message.reply_text("❌ Cancelled. Use /createtoken to start over.")
    return ConversationHandler.END
