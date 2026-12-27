"""Files sent to Trappy (credits mode): images are shown to the model, documents are read as text.

Supported: photos and image files (png, jpg, gif, webp), PDF, DOCX, ZIP (file list + text files inside),
and plain-text formats (txt, md, csv, json, html, css, js, py, ...). Nothing is written to disk.
"""
from __future__ import annotations

import asyncio
import html
import io
import os
import re
import zipfile
from dataclasses import dataclass, field

import httpx

MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024
MAX_TEXT_CHARS = 20_000
MAX_PDF_PAGES = 40
MAX_ZIP_LISTED = 150
MAX_ZIP_MEMBER_BYTES = 200_000
MAX_ZIP_TOTAL_BYTES = 400_000
MAX_IMAGE_SIDE = 1600
MAX_PDF_IMAGE_PAGES = 6
MAX_AUDIO_SECONDS = 30 * 60
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "whisper-large-v3-turbo")

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".oga", ".opus", ".flac", ".webm", ".aac"}
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".xml", ".html", ".htm", ".css", ".scss", ".js", ".mjs", ".jsx", ".ts", ".tsx", ".py",
    ".rs", ".go", ".java", ".c", ".h", ".cpp", ".cs", ".php", ".rb", ".sh", ".sql", ".log", ".rst", ".svg",
}


class UnsupportedFile(Exception):
    """The file cannot be read; the message is shown to the user as is."""


@dataclass
class Incoming:
    kind: str  # "image" (one or more JPEGs, with optional text) or "text"
    name: str
    text: str = ""
    jpegs: list = field(default_factory=list)


def _ext(name: str) -> str:
    return os.path.splitext(name.lower())[1]


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1", errors="replace")


def _clip(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n[... truncated, {len(text) - limit} more characters]"


def to_jpeg(data: bytes) -> bytes:
    """Re-encode any supported image as a JPEG of at most MAX_IMAGE_SIDE px (also validates the image)."""
    from PIL import Image

    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:
        raise UnsupportedFile("I could not open this image.") from exc
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        background = Image.new("RGB", img.size, (255, 255, 255))
        background.paste(img, mask=img.split()[-1])
        img = background
    else:
        img = img.convert("RGB")
    img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=85)
    return out.getvalue()


def read_pdf(data: bytes) -> tuple[str, list]:
    """Return (text, page_images). Scanned PDFs have no text: their page images are returned instead."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise UnsupportedFile("This PDF is password-protected.")
        total = len(reader.pages)
        parts = [(page.extract_text() or "") for page in reader.pages[:MAX_PDF_PAGES]]
        text = "\n\n".join(p.strip() for p in parts if p.strip())
        if text:
            if total > MAX_PDF_PAGES:
                text += f"\n[only the first {MAX_PDF_PAGES} of {total} pages were read]"
            return text, []
        images = []
        for page in reader.pages[:MAX_PDF_IMAGE_PAGES]:
            try:
                biggest = max(page.images, key=lambda im: len(im.data), default=None)
                if biggest is not None:
                    images.append(to_jpeg(biggest.data))
            except Exception:
                continue
    except UnsupportedFile:
        raise
    except Exception as exc:
        raise UnsupportedFile("I could not read this PDF.") from exc
    if not images:
        raise UnsupportedFile("This PDF has no text and no readable page images.")
    note = f"[scanned PDF without text: the first {len(images)} of {total} pages are attached as images]"
    return note, images


def read_docx(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            xml = archive.read("word/document.xml")[:5_000_000].decode("utf-8", errors="replace")
    except Exception as exc:
        raise UnsupportedFile("I could not read this Word document.") from exc
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    return html.unescape(re.sub(r"<[^>]+>", "", xml))


def read_zip(data: bytes) -> str:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except Exception as exc:
        raise UnsupportedFile("I could not open this ZIP.") from exc
    with archive:
        members = [i for i in archive.infolist() if not i.is_dir()][:5000]
        lines = [f"{i.filename} ({i.file_size} bytes)" for i in members[:MAX_ZIP_LISTED]]
        listing = "Files in the ZIP:\n" + "\n".join(lines)
        if len(members) > MAX_ZIP_LISTED:
            listing += f"\n[... {len(members) - MAX_ZIP_LISTED} more files]"
        sections, budget = [], MAX_ZIP_TOTAL_BYTES
        for info in members:
            name = info.filename
            if "node_modules/" in name or "/." in "/" + name or _ext(name) not in TEXT_EXTS:
                continue
            if budget <= 0 or info.file_size > MAX_ZIP_MEMBER_BYTES:
                continue
            try:
                with archive.open(info) as fh:
                    content = fh.read(min(MAX_ZIP_MEMBER_BYTES, budget))
            except Exception:
                continue
            budget -= len(content)
            sections.append(f"--- {name} ---\n{_decode(content).strip()}")
    return _clip(listing + "\n\n" + "\n\n".join(sections))


def extract(name: str, data: bytes) -> Incoming:
    """Turn the raw bytes of a file into something the model can use."""
    ext = _ext(name)
    if ext in IMAGE_EXTS:
        return Incoming("image", name, jpegs=[to_jpeg(data)])
    if ext == ".pdf":
        text, images = read_pdf(data)
        return Incoming("image" if images else "text", name, text=_clip(text), jpegs=images)
    if ext == ".docx":
        return Incoming("text", name, text=_clip(read_docx(data)))
    if ext == ".zip":
        return Incoming("text", name, text=read_zip(data))
    if ext in TEXT_EXTS or ext == "":
        if b"\x00" in data[:2048]:
            raise UnsupportedFile("This file looks binary, I cannot read it.")
        return Incoming("text", name, text=_clip(_decode(data)))
    raise UnsupportedFile(
        f"I can't read {ext} files yet. I can read images, PDF, DOCX, ZIP and text/code files "
        "(txt, md, csv, json, html, css, js, py...)."
    )


def _groq_keys() -> list:
    keys = [k.strip() for k in os.getenv("GROQ_API_KEYS", "").split(",") if k.strip()]
    return keys or ([os.getenv("GROQ_API_KEY", "").strip()] if os.getenv("GROQ_API_KEY", "").strip() else [])


async def transcribe(name: str, data: bytes, client: httpx.AsyncClient | None = None) -> str:
    """Speech to text with Groq Whisper (tries each key when one is rate limited)."""
    keys = _groq_keys()
    if not keys:
        raise UnsupportedFile("Audio transcription is not configured.")
    own = client is None
    client = client or httpx.AsyncClient(timeout=120)
    try:
        for key in keys:
            response = await client.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {key}"},
                data={"model": WHISPER_MODEL, "response_format": "json"},
                files={"file": (name, data)},
            )
            if response.status_code == 429:
                continue
            if response.status_code != 200:
                raise UnsupportedFile("I could not transcribe this audio.")
            text = (response.json().get("text") or "").strip()
            if not text:
                raise UnsupportedFile("I could not hear any speech in this audio.")
            return text
        raise UnsupportedFile("Transcription is busy right now, try again in a minute.")
    except httpx.HTTPError as exc:
        raise UnsupportedFile("I could not transcribe this audio.") from exc
    finally:
        if own:
            await client.aclose()


async def read_attachment(message, bot) -> Incoming:
    """Download the photo, document or audio of a Telegram message and extract it. Raises UnsupportedFile."""
    duration = 0
    if message.photo:
        item, name = message.photo[-1], "photo.jpg"
    elif message.voice:
        item, name, duration = message.voice, "voice.ogg", message.voice.duration or 0
    elif message.audio:
        item, name, duration = message.audio, message.audio.file_name or "audio.mp3", message.audio.duration or 0
    elif message.document:
        item, name = message.document, message.document.file_name or "file"
    elif message.video or message.video_note:
        raise UnsupportedFile("I can't watch videos yet. Send me a screenshot or the audio track instead.")
    else:
        raise UnsupportedFile("No file found in this message.")
    if (item.file_size or 0) > MAX_DOWNLOAD_BYTES:
        raise UnsupportedFile(f"This file is too large (max {MAX_DOWNLOAD_BYTES // 1024 // 1024} MB).")
    if duration > MAX_AUDIO_SECONDS:
        raise UnsupportedFile(f"This audio is too long (max {MAX_AUDIO_SECONDS // 60} minutes).")
    file = await bot.get_file(item.file_id)
    data = bytes(await file.download_as_bytearray())
    if _ext(name) in AUDIO_EXTS or message.voice:
        text = await transcribe(name, data)
        return Incoming("text", name, text="[Audio transcript]\n" + _clip(text))
    return await asyncio.to_thread(extract, name, data)
