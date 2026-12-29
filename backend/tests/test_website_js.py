import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trappy.website import clean_html, clean_html_js  # noqa: E402

GAME = ("<!DOCTYPE html><html><head><title>g</title></head><body><button onclick=\"go()\">Go</button>"
        "<script>let n=0;function go(){n++;document.title=n}</script></body></html>")


def test_x402_mode_still_strips_all_javascript():
    out = clean_html(GAME)
    assert "<script" not in out and "onclick" not in out


def test_credit_mode_keeps_inline_script_and_adds_csp():
    out = clean_html_js(GAME)
    assert "function go()" in out and "onclick" in out
    assert "connect-src 'none'" in out and out.index("Content-Security-Policy") < out.index("<title>")


def test_credit_mode_drops_remote_and_risky_scripts():
    html = ("<!DOCTYPE html><html><head></head><body>"
            "<script src=\"https://evil.example/x.js\"></script>"
            "<script>window.location.href='https://evil.example'</script>"
            "<script>document.cookie='a=b'</script>"
            "<a href=\"javascript:alert(1)\">x</a>"
            "<script>const ok=1</script></body></html>")
    out = clean_html_js(html)
    assert "evil.example/x.js" not in out and "window.location" not in out and "document.cookie" not in out
    assert "javascript:" not in out and "const ok=1" in out


def test_credit_mode_replaces_model_supplied_csp():
    html = ("<!DOCTYPE html><html><head><meta http-equiv=\"Content-Security-Policy\" content=\"default-src *\">"
            "</head><body>hi</body></html>")
    out = clean_html_js(html)
    assert "default-src *" not in out and out.count("Content-Security-Policy") == 1
