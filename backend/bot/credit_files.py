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
from dataclasses import dataclass

MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024
MAX_TEXT_CHARS = 20_000
MAX_PDF_PAGES = 40
MAX_ZIP_LISTED = 150
MAX_ZIP_MEMBER_BYTES = 200_000
MAX_ZIP_TOTAL_BYTES = 400_000
MAX_IMAGE_SIDE = 1600

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".xml", ".html", ".htm", ".css", ".scss", ".js", ".mjs", ".jsx", ".ts", ".tsx", ".py",
    ".rs", ".go", ".java", ".c", ".h", ".cpp", ".cs", ".php", ".rb", ".sh", ".sql", ".log", ".rst", ".svg",
}


class UnsupportedFile(Exception):
    """The file cannot be read; the message is shown to the user as is."""


@dataclass
class Incoming:
    kind: str  # "image" or "text"
    name: str
    text: str = ""
    jpeg: bytes = b""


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


def read_pdf(data: bytes) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise UnsupportedFile("This PDF is password-protected.")
        pages = reader.pages[:MAX_PDF_PAGES]
        parts = [(page.extract_text() or "") for page in pages]
        total = len(reader.pages)
    except UnsupportedFile:
        raise
    except Exception as exc:
        raise UnsupportedFile("I could not read this PDF.") from exc
    text = "\n\n".join(p.strip() for p in parts if p.strip())
    if not text:
        raise UnsupportedFile("This PDF has no selectable text (scanned pages?). Send the pages as images instead.")
    if total > MAX_PDF_PAGES:
        text += f"\n[only the first {MAX_PDF_PAGES} of {total} pages were read]"
    return text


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
        return Incoming("image", name, jpeg=to_jpeg(data))
    if ext == ".pdf":
        return Incoming("text", name, text=_clip(read_pdf(data)))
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


async def read_attachment(message, bot) -> Incoming:
    """Download the photo or document of a Telegram message and extract it. Raises UnsupportedFile."""
    if message.photo:
        item, name = message.photo[-1], "photo.jpg"
    elif message.document:
        item, name = message.document, message.document.file_name or "file"
    else:
        raise UnsupportedFile("No file found in this message.")
    if (item.file_size or 0) > MAX_DOWNLOAD_BYTES:
        raise UnsupportedFile(f"This file is too large (max {MAX_DOWNLOAD_BYTES // 1024 // 1024} MB).")
    file = await bot.get_file(item.file_id)
    data = bytes(await file.download_as_bytearray())
    return await asyncio.to_thread(extract, name, data)
