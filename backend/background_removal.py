"""Background removal with WaveSpeed (wavespeed-ai/image-background-remover, about $0.004 per image).

Used by the agent endpoint (the caller gives a public image URL) and by the Telegram /removebackground command
(the bot downloads the photo and uploads it to WaveSpeed storage: a Telegram file URL contains the bot token and
must never be handed to a third party).
"""
import ipaddress
import mimetypes
import os
from urllib.parse import urlparse

import requests

import wavespeed

MODEL = "wavespeed-ai/image-background-remover"
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_URL_LENGTH = 2048
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def check_image_url(url: str) -> str:
    """Return the cleaned URL, or raise ValueError (message safe to show) if it is not a public https URL"""
    url = (url or "").strip()
    parsed = urlparse(url)
    if len(url) > MAX_URL_LENGTH or parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("imageUrl must be a public https URL")
    host = parsed.hostname.lower()
    if _is_ip(host) or host == "localhost" or host.endswith((".local", ".internal")):
        raise ValueError("imageUrl must be a public https URL")
    return url


def _sniff_extension(data: bytes, filename: str) -> str:
    """The real image type, from its first bytes (a Telegram photo is a JPEG, a document may be a PNG or WebP)"""
    if data.startswith(b"\x89PNG"):
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"\xff\xd8"):
        return ".jpg"
    extension = os.path.splitext(filename)[1].lower()
    if extension in _IMAGE_EXTENSIONS:
        return extension
    raise ValueError("This file is not a JPEG, PNG or WebP image")


def upload_image(data: bytes, filename: str = "photo.jpg") -> str:
    """Put image bytes in WaveSpeed storage and return the URL the models can read"""
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("The image is too big (10 MB maximum)")
    filename = "image" + _sniff_extension(data, filename)
    content_type = mimetypes.guess_type(filename)[0] or "image/jpeg"

    ticket = requests.post(
        f"{wavespeed.BASE}/media/uploads", headers=wavespeed.HEADERS(), timeout=30,
        json={"filename": filename, "size": len(data), "content_type": content_type},
    )
    ticket.raise_for_status()
    info = ticket.json()["data"]
    # the signed upload URL is its own credential: the WaveSpeed API key must not be sent to it
    stored = requests.put(info["upload"]["url"], headers=info["upload"].get("headers") or {}, data=data, timeout=60)
    stored.raise_for_status()
    return info["download_url"]


def remove_background(image_url: str) -> str:
    """Return the URL of the image as a PNG with a transparent background"""
    if getattr(wavespeed, "TEST_MODE", False):
        return "https://picsum.photos/1024/1024"
    task_id = wavespeed._submit(MODEL, {"image": image_url})
    return wavespeed._poll(task_id, max_wait=90)
