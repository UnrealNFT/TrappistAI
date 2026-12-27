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
    """Same TelegramChat as x402, but with credits-flavoured captions and a single live status message."""

    _status_msg = None
    _status_text = ""

    async def status(self, text: str) -> None:
        """Keep ONE status message and edit it as the agent progresses (instead of one message per step)."""
        text = f"⏳ {text}"
        if text == self._status_text:
            return
        try:
            if self._status_msg is None:
                self._status_msg = await self.bot.send_message(self.chat_id, text, disable_notification=True)
            else:
                await self._status_msg.edit_text(text)
            self._status_text = text
        except Exception:
            pass  # status is best-effort, never block the flow

    async def clear_status(self) -> None:
        """Remove the status message once the final answer is ready."""
        msg, self._status_msg, self._status_text = self._status_msg, None, ""
        if msg is not None:
            try:
                await msg.delete()
            except Exception:
                pass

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