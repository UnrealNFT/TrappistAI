import asyncio
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import casper_webhook as cw  # noqa: E402

TOKEN_ADDRESS = "1c16848b50594d2a3380d9f15b82c7b8a370eec8c9c7e6fbb16bd2cae36145ae"


@pytest.mark.parametrize(
    "network, base",
    [("testnet", "https://ghostminter.dev.make.services"), ("mainnet", "https://ghostminter.com")],
)
def test_success_notification_links_to_the_real_token_page(monkeypatch, network, base):
    sent = []

    async def send(chat_id, text, reply_markup=None):
        sent.append(reply_markup)
        return True

    async def tx_status(tx_hash, net):
        return True, None, None

    async def token(symbol, owner, net, retries=5):
        return {"token_address": TOKEN_ADDRESS, "contract_hash": "c" * 64, "market_cap": "2000000000"}

    monkeypatch.setattr(cw, "_send_telegram_message", send)
    monkeypatch.setattr(cw, "_check_transaction_status", tx_status)
    monkeypatch.setattr(cw, "_get_token_from_ghostminter", token)
    payload = cw.TokenCreatedWebhook(
        tx_hash="a" * 64, tx_data={"name": "Coin", "symbol": "COIN"}, init_data="x" * 20, network=network
    )
    asyncio.run(cw._process_token_created(1, payload))

    urls = [button["url"] for row in sent[0]["inline_keyboard"] for button in row]
    assert f"{base}/tokens/{TOKEN_ADDRESS}" in urls
    assert not any("/trade/" in url or "/token/" in url for url in urls)
