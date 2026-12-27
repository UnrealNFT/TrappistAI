"""Permanent hosting for assets uploaded by the Trappy credits agent.

R2 first (same bucket as the gallery), catbox.moe as a fallback. A temporary URL (WaveSpeed, ~7 days) is never
returned as if it were permanent: if both hosts fail, the caller gets an error and keeps the temporary link.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

import requests

import r2_storage

CATBOX_API = "https://catbox.moe/user/api.php"
_EXT_RE = re.compile(r"^\.[a-z0-9]{1,5}$")
_ASSET_TYPES = {
    ".mp3": "music", ".wav": "music", ".mp4": "video", ".webm": "video", ".glb": "3d", ".gltf": "3d",
}


ASSET_TYPE_BY_EXT = {
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image",
    ".mp3": "music", ".wav": "music", ".mp4": "video", ".webm": "video", ".glb": "3d", ".gltf": "3d",
}


class StorageError(Exception):
    pass


def clean_ext(ext: str | None) -> str:
    ext = (ext or ".png").lower()
    return ext if _EXT_RE.match(ext) else ".png"


def catbox_upload(data: bytes, ext: str) -> str | None:
    try:
        resp = requests.post(CATBOX_API, data={"reqtype": "fileupload"},
                             files={"fileToUpload": (f"asset{ext}", data)}, timeout=120)
        url = resp.text.strip()
        if resp.status_code == 200 and url.startswith("https://"):
            return url
    except requests.RequestException as exc:
        print(f"⚠️ catbox upload failed ({exc})")
    return None


def store_permanent(data: bytes, ext: str | None = ".png") -> str:
    """R2, then catbox. Raises StorageError if neither worked."""
    ext = clean_ext(ext)
    url = r2_storage.upload_bytes(data, _ASSET_TYPES.get(ext, "image"), ext) or catbox_upload(data, ext)
    if not url:
        raise StorageError("No permanent host available (R2 and catbox both failed)")
    return url


def is_permanent_url(url: str) -> bool:
    """True only for URLs on our own hosts (R2 public bucket, catbox), so a gallery cannot point anywhere else."""
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host == "catbox.moe" or host.endswith(".catbox.moe"):
        return True
    r2_host = (urlparse(r2_storage.R2_PUBLIC_URL).hostname or "").lower()
    return bool(r2_host) and host == r2_host
