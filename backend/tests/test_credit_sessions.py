import json
import sys
from pathlib import Path
from types import SimpleNamespace

backend = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(backend))
sys.path.insert(0, str(backend / "bot"))

from credit_toolbox import CreditToolbox  # noqa: E402
from trappy.website import SiteStore, Site  # noqa: E402


def make_toolbox(tmp_path):
    tb = object.__new__(CreditToolbox)
    tb.settings = SimpleNamespace(data_dir=tmp_path)
    tb.assets = {}
    tb.active_jobs = {}
    tb.sites = SiteStore(tmp_path / "sites")
    tb._assets_path = tmp_path / "assets.json"
    tb.client = SimpleNamespace()
    tb._site_tasks = set()
    return tb


def write_memory(tmp_path, chat_id, text):
    mem = tmp_path / "memory" / f"{chat_id}.json"
    mem.parent.mkdir(parents=True, exist_ok=True)
    mem.write_text(json.dumps({"messages": [{"role": "user", "content": text}]}))


def test_save_load_roundtrip_restores_conversation_assets_and_site(tmp_path):
    tb = make_toolbox(tmp_path)
    write_memory(tmp_path, 1, "hello")
    tb.assets[1] = {"logo": "http://x/logo.png"}
    tb.sites.save(1, Site("<html>v1</html>", "http://site"))
    assert tb.session_save(1, "my site")["name"] == "my_site"

    tb.session_reset(1)
    assert not (tmp_path / "memory" / "1.json").exists()
    assert tb.sites.load(1) is None and tb.get_assets(1) == {}

    assert tb.session_load(1, "my_site")["assets"] == 1
    assert json.loads((tmp_path / "memory" / "1.json").read_text())["messages"][0]["content"] == "hello"
    assert tb.get_assets(1) == {"logo": "http://x/logo.png"}
    assert tb.sites.load(1).html == "<html>v1</html>"


def test_sessions_are_private_to_each_chat(tmp_path):
    tb = make_toolbox(tmp_path)
    write_memory(tmp_path, 1, "secret")
    tb.session_save(1, "mine")
    assert tb.session_list(2) == []
    assert "error" in tb.session_load(2, "mine")


def test_empty_conversation_is_not_saved_and_delete_works(tmp_path):
    tb = make_toolbox(tmp_path)
    assert "error" in tb.session_save(1, "empty")
    write_memory(tmp_path, 1, "hi")
    tb.session_save(1, "a")
    assert [n for n, _ in tb.session_list(1)] == ["a"]
    assert tb.session_delete(1, "a") and tb.session_list(1) == []


def test_website_writer_hints_low_reasoning_and_falls_back_when_refused(monkeypatch):
    import asyncio
    import credit_toolbox
    from credit_toolbox import CreditLLM
    from trappy.brain import LLM, LLMError

    seen = []

    async def fake_chat(self, messages, tools, max_tokens=3000, extra=None):
        seen.append((messages, extra))
        if extra:
            raise LLMError('The LLM answered HTTP 400: Reasoning is mandatory')
        return {"content": "ok"}

    monkeypatch.setattr(LLM, "chat", fake_chat)
    monkeypatch.setattr(CreditLLM, "_reasoning_hint_refused", False)
    llm = CreditLLM(SimpleNamespace(llm_model="m"), http=object())
    original = [{"role": "system", "content": "writer"}, {"role": "user", "content": "site"}]
    assert asyncio.run(llm.chat(original, tools=[], max_tokens=16000)) == {"content": "ok"}
    assert [e for _, e in seen] == [{"reasoning": {"effort": "low"}}, None]
    assert "compact" in seen[1][0][0]["content"] and original[0]["content"] == "writer"

    seen.clear()  # once refused, no more wasted attempts; the agent (with tools) is never touched
    asyncio.run(llm.chat(original, tools=[]))
    asyncio.run(llm.chat(original, tools=[{"type": "function"}]))
    assert [e for _, e in seen] == [None, None]


def test_auto_name_uses_site_title_then_first_request_then_never_overwrites(tmp_path):
    tb = make_toolbox(tmp_path)
    write_memory(tmp_path, 1, "fais moi un site pour mon projet lune")
    assert tb.session_save(1)["name"] == "fais_moi_un_site_pour"
    tb.sites.save(1, Site("<html><title>KEPLER DISCOVERY — Explorez</title></html>"))
    assert tb.session_save(1)["name"] == "KEPLER_DISCOVERY_Explorez"
    assert tb.session_save(1)["name"] == "KEPLER_DISCOVERY_Explorez_2"
    write_memory(tmp_path, 2, "yo")
    assert tb.session_save(2)["name"].startswith("session_")


def test_saved_sessions_are_published_to_the_website_and_deleted_with_it(tmp_path):
    import asyncio

    calls = []

    async def push_session(name, title, count, site_url, assets):
        calls.append(("push", name, title, count, site_url, assets))

    async def drop_session(name):
        calls.append(("drop", name))

    async def scenario():
        tb = make_toolbox(tmp_path)
        tb.client = SimpleNamespace(push_session=push_session, drop_session=drop_session)
        write_memory(tmp_path, 1, "build me a rocket site please")
        tb.assets[1] = {"logo": "https://r2/logo.png"}
        tb.sites.save(1, Site("<title>Rocket</title>", "https://site.example"))
        name = tb.session_save(1)["name"]
        tb.session_delete(1, name)
        await asyncio.gather(*tb._site_tasks)
        return name

    name = asyncio.run(scenario())
    assert calls == [("push", name, "Rocket", 1, "https://site.example", {"logo": "https://r2/logo.png"}),
                     ("drop", name)]


def test_prepare_token_summary_shows_real_balance_and_warns_when_short(tmp_path):
    import asyncio
    from decimal import Decimal

    tb = make_toolbox(tmp_path)
    tb.pending = {}
    tb.network_of = lambda chat_id: "mainnet"
    tb.assets = {1: {"website": "https://site.example"}}
    tb.client = SimpleNamespace(http=None)

    async def fee(network):
        return Decimal("5")

    async def short(network):
        return Decimal("461.56")

    asked = []

    class Chat:
        async def ask_confirmation(self, pending):
            asked.append(pending.summary)

    tb._mint_fee_cspr = fee
    tb._linked_balance_cspr = short
    args = {"name": "Tomahawk", "symbol": "TOMA", "description": "missile meme", "logo_url": "https://x/logo.png"}
    result = asyncio.run(tb._prepare_token(args, 1, 2, Chat()))

    assert result["status"] == "waiting_for_user_confirmation"
    assert "Wallet balance: 461.56 CSPR" in asked[0]
    assert "less than the 1,005 CSPR needed" in asked[0]

    async def unknown(network):
        return None

    tb._linked_balance_cspr = unknown
    asyncio.run(tb._prepare_token(args, 1, 2, Chat()))
    assert "Wallet balance" not in asked[1]


def test_send_website_files_sends_html_and_zip(tmp_path):
    import asyncio
    import zipfile
    tb = make_toolbox(tmp_path)
    tb.sites.save(5, Site("<html><body>hi</body></html>", "https://x.ship.place/"))
    sent = []

    class Chat:
        async def document(self, path, caption=""):
            sent.append((Path(path).name, Path(path).read_bytes()))

    result = asyncio.run(tb._send_website_files(5, Chat()))
    assert result["sent_to_user"] and [n for n, _ in sent] == ["index.html", "website.zip"]
    import io
    assert zipfile.ZipFile(io.BytesIO(sent[1][1])).read("website/index.html") == b"<html><body>hi</body></html>"
    assert "error" in asyncio.run(tb._send_website_files(99, Chat()))
