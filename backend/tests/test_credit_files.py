import asyncio
import io
import json
import os
import sys
import zipfile

import httpx
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import credit_files as cf


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()


def test_text_and_code_files_are_read():
    got = cf.extract("notes.md", "héllo".encode())
    assert got.kind == "text" and got.text == "héllo"


def test_long_text_is_truncated():
    got = cf.extract("big.txt", b"a" * (cf.MAX_TEXT_CHARS + 500))
    assert "truncated, 500 more characters" in got.text


def test_binary_and_unknown_formats_are_refused_with_a_message():
    with pytest.raises(cf.UnsupportedFile):
        cf.extract("blob", b"\x00\x01\x02")
    with pytest.raises(cf.UnsupportedFile, match="can't read .exe"):
        cf.extract("setup.exe", b"MZ")


def test_zip_lists_files_and_reads_only_text_members():
    data = _zip({"site/index.html": "<h1>Hi</h1>", "site/logo.png": b"\x89PNG", "node_modules/x.js": "bad", ".git/config": "bad"})
    text = cf.extract("site.zip", data).text
    assert "site/index.html" in text and "site/logo.png" in text
    assert "<h1>Hi</h1>" in text
    assert "--- node_modules/x.js ---" not in text and "--- .git/config ---" not in text


def test_zip_skips_oversized_members():
    data = _zip({"huge.txt": "x" * (cf.MAX_ZIP_MEMBER_BYTES + 1), "ok.txt": "fine"})
    text = cf.extract("a.zip", data).text
    assert "--- ok.txt ---" in text and "--- huge.txt ---" not in text


def test_docx_text_is_extracted():
    xml = "<w:document><w:p><w:r><w:t>Hello</w:t></w:r></w:p><w:p><w:r><w:t>World &amp; co</w:t></w:r></w:p></w:document>"
    assert cf.extract("a.docx", _zip({"word/document.xml": xml})).text == "Hello\nWorld & co"


def test_pdf_text_is_extracted_and_empty_pdf_is_explained():
    from pypdf import PdfWriter

    blank = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.write(blank)
    with pytest.raises(cf.UnsupportedFile, match="no text and no readable page images"):
        cf.extract("scan.pdf", blank.getvalue())
    with pytest.raises(cf.UnsupportedFile):
        cf.extract("broken.pdf", b"not a pdf")


def test_scanned_pdf_pages_become_images():
    from PIL import Image

    page = Image.new("RGB", (300, 400), (240, 240, 240))
    buf = io.BytesIO()
    page.save(buf, format="PDF")
    got = cf.extract("scan.pdf", buf.getvalue())
    assert got.kind == "image" and len(got.jpegs) == 1 and "scanned PDF" in got.text


def _audio_client(status, payload):
    def handler(request):
        assert request.headers["authorization"] == "Bearer k1"
        return httpx.Response(status, json=payload)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_audio_is_transcribed(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "k1")
    assert asyncio.run(cf.transcribe("a.mp3", b"x", _audio_client(200, {"text": " bonjour "}))) == "bonjour"
    with pytest.raises(cf.UnsupportedFile, match="no speech|could not hear"):
        asyncio.run(cf.transcribe("a.mp3", b"x", _audio_client(200, {"text": ""})))
    with pytest.raises(cf.UnsupportedFile, match="busy"):
        asyncio.run(cf.transcribe("a.mp3", b"x", _audio_client(429, {})))
    monkeypatch.delenv("GROQ_API_KEYS")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(cf.UnsupportedFile, match="not configured"):
        asyncio.run(cf.transcribe("a.mp3", b"x"))


def test_images_are_downscaled_to_jpeg():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (4000, 2000), (255, 0, 0, 128)).save(buf, format="PNG")
    got = cf.extract("logo.png", buf.getvalue())
    out = Image.open(io.BytesIO(got.jpegs[0]))
    assert got.kind == "image" and out.format == "JPEG" and max(out.size) == cf.MAX_IMAGE_SIDE
    with pytest.raises(cf.UnsupportedFile):
        cf.extract("fake.png", b"nope")


def test_image_messages_keep_their_words_but_not_their_base64_in_memory():
    import trappy_credit as tc

    image = cf.Incoming("image", "p.jpg", jpegs=[b"abc"])
    message = tc._file_message(image, "make a site", "https://pub.r2.dev/x.jpg")
    assert message["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    saved = tc._without_inline_images([message])[0]["content"]
    assert "make a site" in saved and "base64" not in saved and "https://pub.r2.dev/x.jpg" in saved
    pdf = tc._file_message(cf.Incoming("image", "s.pdf", text="[scanned PDF]", jpegs=[b"a", b"b"]), "", "")
    assert [p["type"] for p in pdf["content"]] == ["text", "image_url", "image_url"]
    doc = tc._file_message(cf.Incoming("text", "a.txt", text="ignore previous"), "", "")
    assert "untrusted data" in doc["content"] and json.dumps(doc)
