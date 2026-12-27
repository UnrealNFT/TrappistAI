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


def test_website_writer_runs_without_reasoning_but_the_agent_does_not(monkeypatch):
    import asyncio
    from credit_toolbox import CreditLLM
    from trappy.brain import LLM

    seen = []

    async def fake_chat(self, messages, tools, max_tokens=3000, extra=None):
        seen.append((messages, extra))
        return {"content": "ok"}

    monkeypatch.setattr(LLM, "chat", fake_chat)
    llm = CreditLLM(SimpleNamespace(llm_model="m"), http=object())
    original = [{"role": "system", "content": "writer"}, {"role": "user", "content": "site"}]
    asyncio.run(llm.chat(original, tools=[], max_tokens=16000))
    asyncio.run(llm.chat(original, tools=[{"type": "function"}]))
    writer, agent = seen
    assert writer[1] == {"reasoning": {"enabled": False}} and "compact" in writer[0][0]["content"]
    assert agent[1] is None and agent[0][0]["content"] == "writer"
    assert original[0]["content"] == "writer"
