"""Telegram /removebackground: charged in USD credits, the photo goes through our server (never a token-bearing URL)."""
import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND = str(Path(__file__).resolve().parent.parent)
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:5432/x")
os.environ.setdefault("BOT_TOKEN", "123:test-token")
sys.path.insert(0, BACKEND)
_path = list(sys.path)
import bot.bot as tg  # noqa: E402

sys.path[:] = _path  # importing the bot puts its own folder first: keep the other tests' imports unchanged
from telegram.ext import ConversationHandler  # noqa: E402


class Sent:
    def __init__(self, log, text):
        self.log, self.text = log, text

    async def edit_text(self, text, **kwargs):
        self.log.append(("edit", text))

    async def delete(self):
        self.log.append(("delete", self.text))


class Message:
    def __init__(self, photo=None, document=None, reply_to=None):
        self.photo, self.document, self.reply_to_message, self.log = photo or [], document, reply_to, []

    async def reply_text(self, text, **kwargs):
        self.log.append(("text", text))
        return Sent(self.log, text)

    async def reply_document(self, document, caption=""):
        self.log.append(("document", document))


class TelegramFile:
    async def download_as_bytearray(self):
        return bytearray(b"JPEGDATA")


class Bot:
    def __init__(self):
        self.requested = []

    async def get_file(self, file_id):
        self.requested.append(file_id)
        return TelegramFile()


def photo(file_size=1000):
    return SimpleNamespace(file_id="F1", file_size=file_size)


def update_for(message):
    return SimpleNamespace(message=message, effective_user=SimpleNamespace(id=7, username="djaf"))


@pytest.fixture
def env(monkeypatch):
    state = {"credits": 1.0, "charged": [], "refunded": [], "uploads": [], "removed": []}

    def consume(uid, amount, username=""):
        if state["credits"] < amount:
            return {"success": False}
        state["credits"] -= amount
        state["charged"].append(amount)
        return {"success": True}

    monkeypatch.setattr(tg, "consume_credits_usd", consume)
    monkeypatch.setattr(tg, "add_credits_usd", lambda uid, amount: state["refunded"].append(amount) or 0.0)
    monkeypatch.setattr(tg, "get_credits_usd", lambda uid: {"total_usd_equivalent": state["credits"]})
    monkeypatch.setattr(tg.background_removal, "upload_image",
                        lambda data, name: state["uploads"].append((bytes(data), name)) or "https://ws.example/in.jpg")
    monkeypatch.setattr(tg.background_removal, "remove_background",
                        lambda url: state["removed"].append(url) or "https://ws.example/out.png")
    return SimpleNamespace(state=state, context=SimpleNamespace(bot=Bot()))


def run(env, message):
    return asyncio.run(tg.cmd_removebackground(update_for(message), env.context))


def test_a_photo_sent_with_the_command_is_cut_out_for_the_flat_price(env):
    message = Message(photo=[photo()])
    assert run(env, message) == ConversationHandler.END
    assert env.state["charged"] == [0.015]
    assert env.state["uploads"] == [(b"JPEGDATA", "photo.jpg")]  # uploaded from our side, no Telegram file URL
    assert env.state["removed"] == ["https://ws.example/in.jpg"]
    assert ("document", "https://ws.example/out.png") in message.log


def test_replying_to_a_photo_works(env):
    assert run(env, Message(reply_to=Message(photo=[photo()]))) == ConversationHandler.END
    assert env.state["charged"] == [0.015] and env.state["removed"]


def test_without_a_photo_it_asks_for_one_and_charges_nothing(env):
    assert run(env, Message()) == tg.S_RMBG_IMAGE
    assert env.state["charged"] == []


def test_no_credits_no_processing(env):
    env.state["credits"] = 0.01
    message = Message(photo=[photo()])
    run(env, message)
    assert env.state["uploads"] == [] and any("Insufficient" in text for kind, text in message.log if kind == "text")


def test_a_failure_refunds_the_credits(env, monkeypatch):
    def boom(url):
        raise RuntimeError("WaveSpeed down")

    monkeypatch.setattr(tg.background_removal, "remove_background", boom)
    message = Message(photo=[photo()])
    run(env, message)
    assert env.state["charged"] == [0.015] and env.state["refunded"] == [0.015]
    assert not any(kind == "document" for kind, _ in message.log)


def test_a_huge_image_is_refused_before_charging(env):
    run(env, Message(photo=[photo(file_size=tg.background_removal.MAX_IMAGE_BYTES + 1)]))
    assert env.state["charged"] == [] and env.context.bot.requested == []


def test_3d_and_video_images_are_staged_on_our_side_never_as_a_telegram_url(env):
    class WithPath(TelegramFile):
        file_path = "https://api.telegram.org/file/bot123:SECRET/photos/1.jpg"

    class SpyBot(Bot):
        async def get_file(self, file_id):
            return WithPath()

    env.context.bot = SpyBot()
    url = asyncio.run(tg._stage_image(env.context, "F1"))
    assert url == "https://ws.example/in.jpg" and "SECRET" not in url
    assert env.state["uploads"] == [(b"JPEGDATA", "photo.jpg")]


def test_the_uploaded_type_comes_from_the_bytes_not_the_name(monkeypatch):
    import requests

    sent = []

    class Reply:
        def __init__(self, body=None):
            self.body = body

        def raise_for_status(self):
            pass

        def json(self):
            return self.body

    def post(url, **kwargs):
        sent.append(kwargs["json"])
        return Reply({"data": {"download_url": "https://ws/x", "upload": {"url": "https://up/x", "headers": {}}}})

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "put", lambda url, **kwargs: Reply())
    tg.background_removal.upload_image(b"\x89PNG\r\n" + b"0" * 20, "photo.jpg")
    assert sent[0]["filename"] == "image.png" and sent[0]["content_type"] == "image/png"
    with pytest.raises(ValueError, match="not a JPEG"):
        tg.background_removal.upload_image(b"MZ not an image", "evil.exe")
