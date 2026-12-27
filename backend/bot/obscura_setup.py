"""Make sure the Obscura headless browser exists on the worker.

Piranai-bot runs on Render's Python runtime, which has no Obscura binary (only the Docker
images install it). Without it Trappy's screenshot, browse and web search tools all fail.
The binary is downloaded once into the persistent data dir and reused after every deploy.
"""
from __future__ import annotations

import logging
import os
import stat
import tarfile
import tempfile
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

OBSCURA_URL = os.getenv(
    "OBSCURA_DOWNLOAD_URL",
    "https://github.com/h4ckf0r0day/obscura/releases/download/v0.2.9/obscura-x86_64-linux.tar.gz",
)


def _current_binary() -> str:
    from trappy import obscura
    return obscura._find_obscura_bin()


def ensure_obscura(data_dir: str) -> str:
    """Return the path to a working Obscura binary, downloading it if missing ('' on failure)."""
    found = _current_binary()
    if found:
        return found

    target = Path(data_dir) / "bin" / "obscura"
    if not target.exists():
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory() as tmp:
                archive = Path(tmp) / "obscura.tar.gz"
                with httpx.stream("GET", OBSCURA_URL, follow_redirects=True, timeout=120) as resp:
                    resp.raise_for_status()
                    with open(archive, "wb") as fh:
                        for chunk in resp.iter_bytes():
                            fh.write(chunk)
                with tarfile.open(archive) as tar:
                    member = next((m for m in tar.getmembers()
                                   if m.isfile() and os.path.basename(m.name) == "obscura"), None)
                    if member is None:
                        raise RuntimeError("obscura binary not found in archive")
                    source = tar.extractfile(member)
                    partial = target.with_suffix(".part")
                    with open(partial, "wb") as out:
                        out.write(source.read())
                    partial.chmod(partial.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
                    partial.replace(target)
        except Exception as exc:
            logger.warning("Could not install Obscura (screenshots and web browsing disabled): %s", exc)
            return ""

    os.environ["OBSCURA_BIN"] = str(target)
    logger.info("Obscura ready: %s", target)
    return str(target)
