"""TelegramChat — the Chat protocol for Trappy Credit.

Reuses trappy.bot.TelegramChat which implements the Chat protocol from trappy.tools.
The only difference from x402 mode is the caption text ("paid with credits" instead
of "paid with x402"). We subclass to override that.
"""

from __future__ import annotations

import logging

from trappy.bot import TelegramChat as _BaseChat

log = logging.getLogger(__name__)


class TelegramChat(_BaseChat):
    """Same TelegramChat as x402, but with credits-flavoured captions."""

    async def ask_logo_approval(self, pending_logo, cost_usd: float) -> None:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup
        await self.bot.send_photo(
            self.chat_id, pending_logo.url,
            caption=f"Logo (paid with credits)\nDoes it look good?",
        )
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Approve", callback_data=f"logo_ok:{pending_logo.id}"),
            InlineKeyboardButton("🔄 Regenerate", callback_data=f"logo_regen:{pending_logo.id}"),
        ]])
        await self.bot.send_message(self.chat_id, "Choose:", reply_markup=keyboard)