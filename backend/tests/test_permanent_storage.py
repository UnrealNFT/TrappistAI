import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import permanent_storage as ps  # noqa: E402


def test_r2_is_used_first_and_catbox_is_not_called(monkeypatch):
    monkeypatch.setattr(ps.r2_storage, "upload_bytes", lambda data, kind, ext: f"https://r2/{kind}{ext}")
    monkeypatch.setattr(ps, "catbox_upload", lambda *a: pytest.fail("catbox must not be used"))
    assert ps.store_permanent(b"x", ".glb") == "https://r2/3d.glb"
    assert ps.store_permanent(b"x", ".mp3") == "https://r2/music.mp3"


def test_catbox_is_the_fallback_when_r2_is_missing_or_fails(monkeypatch):
    monkeypatch.setattr(ps.r2_storage, "upload_bytes", lambda *a: None)
    monkeypatch.setattr(ps, "catbox_upload", lambda data, ext: "https://files.catbox.moe/a" + ext)
    assert ps.store_permanent(b"x", ".png") == "https://files.catbox.moe/a.png"


def test_no_host_raises_instead_of_returning_a_temporary_url(monkeypatch):
    monkeypatch.setattr(ps.r2_storage, "upload_bytes", lambda *a: None)
    monkeypatch.setattr(ps, "catbox_upload", lambda *a: None)
    with pytest.raises(ps.StorageError):
        ps.store_permanent(b"x", ".png")


def test_weird_extensions_are_sanitised(monkeypatch):
    seen = []
    monkeypatch.setattr(ps.r2_storage, "upload_bytes", lambda data, kind, ext: seen.append(ext) or "https://r2/x")
    ps.store_permanent(b"x", "/../../etc/passwd")
    ps.store_permanent(b"x", None)
    assert seen == [".png", ".png"]


def test_only_our_own_hosts_count_as_permanent(monkeypatch):
    monkeypatch.setattr(ps.r2_storage, "R2_PUBLIC_URL", "https://pub.r2.example")
    assert ps.is_permanent_url("https://pub.r2.example/image/a.png")
    assert ps.is_permanent_url("https://files.catbox.moe/a.png")
    assert not ps.is_permanent_url("https://evil.example/a.png")
    assert not ps.is_permanent_url("https://catbox.moe.evil.example/a.png")
    assert not ps.is_permanent_url("http://files.catbox.moe/a.png")
