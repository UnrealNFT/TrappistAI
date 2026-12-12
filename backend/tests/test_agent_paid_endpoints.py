"""Paid agent endpoints: remove-background and llm/chat, plus the forged payment-proof regression."""
import asyncio
import base64
import json
import os
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:5432/x")

import agent_llm  # noqa: E402
import agent_payments as ap  # noqa: E402
import background_removal  # noqa: E402
import main  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

WALLET = "02" + "ab" * 33
PROOF = {"PAYMENT-SIGNATURE": base64.b64encode(json.dumps({"deployJson": {"deploy": {}}, "wallet": WALLET}).encode()).decode()}
CAT = "https://img.example.com/cat.png"


@pytest.fixture
def api(monkeypatch):
    main.limiter.reset()
    monkeypatch.setattr(ap, "get_cspr_usd_rate", lambda: 0.0021)
    monkeypatch.setattr(main.wavespeed, "check_wavespeed_status", lambda: True)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    state = {"claimed": set(), "failed": [], "recorded": [], "settlements": 0}

    async def settle(deploy_json, wallet, resource, price_usd=None, expected_payer=None):
        state["settlements"] += 1
        return {"deploy_hash": "a" * 64, "amount_motes": 24_000_000_000, "amount_cspr": 24.0,
                "cost_usd": ap.get_resource_price(resource), "wallet": wallet}

    def claim(tx, *args, **kwargs):
        if tx in state["claimed"]:
            return False
        state["claimed"].add(tx)
        return True

    monkeypatch.setattr(main, "settle_agent_payment", settle)
    monkeypatch.setattr(main, "claim_agent_payment", claim)
    monkeypatch.setattr(main, "mark_agent_payment_failed", lambda tx, reason="": (
        state["failed"].append(reason), state["claimed"].discard(tx)))
    monkeypatch.setattr(main, "_record_agent_payment", lambda *args: state["recorded"].append(args))
    return type("Api", (), {"client": TestClient(main.app), "state": state, "monkeypatch": monkeypatch})


def post(api, path, body, headers=None):
    return api.client.post(path, json={"wallet": WALLET, **body}, headers=headers or {})


def decode_challenge(response):
    return json.loads(base64.b64decode(response.headers["PAYMENT-REQUIRED"]))["accepts"][0]


# --- the unsigned "gate" proof is no payment ---------------------------------------------------------------
def forged_gate_headers(path):
    now = int(time.time())
    challenge = {"type": "resource-payment-gate", "resource": path, "amount": 0.0001, "currency": "CSPR",
                 "issued_at": now, "expires_at": now + 300, "nonce": "x", "service": "trappistai"}
    token = base64.urlsafe_b64encode(json.dumps(challenge).encode()).decode()
    proof = {"receipt": {"status": "confirmed", "amount": 0.0001, "currency": "CSPR"}}
    return {"X-PAYMENT-CHALLENGE": token, "X-PAYMENT-PROOF": json.dumps(proof)}


@pytest.mark.parametrize("path,body", [
    ("/api/v1/agent/generate/image", {"prompt": "a free image"}),
    ("/api/v1/agent/tts", {"text": "free speech"}),
    ("/api/v1/agent/generate/music", {"lyrics": "free"}),
    ("/api/v1/agent/remove-background", {"imageUrl": CAT}),
    ("/api/v1/agent/llm/chat", {"messages": [{"role": "user", "content": "hi"}]}),
])
def test_a_forged_gate_proof_does_not_pay(api, path, body):
    generated = []
    api.monkeypatch.setattr(main.wavespeed, "generate_image", lambda p: generated.append(p) or "https://x/y.png")
    api.monkeypatch.setattr(main.tts, "TTS_AVAILABLE", True)
    response = post(api, path, body, forged_gate_headers(path))
    assert response.status_code == 402 and generated == []


# --- remove-background -------------------------------------------------------------------------------------
def test_remove_background_costs_a_cent_and_a_half_in_cspr(api):
    response = post(api, "/api/v1/agent/remove-background", {"imageUrl": CAT})
    assert response.status_code == 402
    offer = decode_challenge(response)
    assert offer["extra"]["usdPrice"] == "0.015" and abs(float(offer["extra"]["csprPrice"]) - 0.015 / 0.0021) < 0.01
    assert api.state["settlements"] == 0


@pytest.mark.parametrize("url", ["http://img.example.com/a.png", "https://127.0.0.1/a.png", "https://localhost/a.png",
                                 "https://user:pw@img.example.com/a.png", "https://[::1]/a.png", "not a url"])
def test_a_non_public_image_url_is_refused_before_any_payment(api, url):
    response = post(api, "/api/v1/agent/remove-background", {"imageUrl": url}, PROOF)
    assert response.status_code == 400 and api.state["settlements"] == 0


def test_remove_background_delivers_after_payment_and_refuses_a_replay(api):
    seen = []
    api.monkeypatch.setattr(background_removal, "remove_background", lambda url: seen.append(url) or "https://out/cut.png")
    first = post(api, "/api/v1/agent/remove-background", {"imageUrl": CAT}, PROOF)
    assert first.status_code == 200 and first.json()["url"] == "https://out/cut.png" and seen == [CAT]
    assert first.json()["costUsd"] == 0.015 and "PAYMENT-RESPONSE" in first.headers
    assert api.state["recorded"][0][4] == "remove_bg"

    replay = post(api, "/api/v1/agent/remove-background", {"imageUrl": CAT}, PROOF)
    assert replay.status_code == 400 and seen == [CAT]  # not processed twice


def test_a_failed_removal_releases_the_payment_for_a_retry(api):
    def boom(url):
        raise RuntimeError("WaveSpeed down")
    api.monkeypatch.setattr(background_removal, "remove_background", boom)
    response = post(api, "/api/v1/agent/remove-background", {"imageUrl": CAT}, PROOF)
    assert response.status_code == 502 and "SAME payment" in response.json()["detail"]
    assert api.state["failed"] and "a" * 64 not in api.state["claimed"]


# --- one payment, one result ------------------------------------------------------------------------------
def test_a_payment_replayed_on_the_image_endpoint_generates_once(api):
    generated = []
    api.monkeypatch.setattr(main.wavespeed, "generate_image", lambda p: generated.append(p) or "https://x/y.png")
    first = post(api, "/api/v1/agent/generate/image", {"prompt": "a cat"}, PROOF)
    replay = post(api, "/api/v1/agent/generate/image", {"prompt": "a dog"}, PROOF)
    assert first.status_code == 200 and replay.status_code == 400 and generated == ["a cat"]


def test_a_down_generation_service_is_detected_before_any_payment(api):
    api.monkeypatch.setattr(main.wavespeed, "check_wavespeed_status", lambda: False)
    for path, body in [("/api/v1/agent/generate/music", {"lyrics": "x"}),
                       ("/api/v1/agent/generate/3d", {"imageUrl": CAT}),
                       ("/api/v1/agent/generate/video", {"prompt": "waves"})]:
        assert post(api, path, body, PROOF).status_code == 503
    assert api.state["settlements"] == 0 and api.state["claimed"] == set()


@pytest.mark.parametrize("path,body", [
    ("/api/v1/agent/generate/3d", {"imageUrl": "http://127.0.0.1/a.png"}),
    ("/api/v1/agent/generate/3d", {"imageUrl": ""}),
    ("/api/v1/agent/generate/video", {"prompt": "waves", "imageUrl": "https://169.254.169.254/latest"}),
])
def test_the_image_url_of_3d_and_video_must_be_a_public_https_url(api, path, body):
    assert post(api, path, body, PROOF).status_code == 400 and api.state["settlements"] == 0


# --- llm ---------------------------------------------------------------------------------------------------
MESSAGES = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]


def test_llm_costs_half_a_cent(api):
    response = post(api, "/api/v1/agent/llm/chat", {"messages": MESSAGES})
    assert response.status_code == 402 and decode_challenge(response)["extra"]["usdPrice"] == "0.005"


def test_llm_needs_the_openrouter_key(api, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY")
    assert post(api, "/api/v1/agent/llm/chat", {"messages": MESSAGES}).status_code == 503


def test_llm_refuses_an_oversized_request_before_any_payment(api):
    huge = [{"role": "user", "content": "x" * (agent_llm.MAX_PROMPT_CHARS + 1)}]
    response = post(api, "/api/v1/agent/llm/chat", {"messages": huge}, PROOF)
    assert response.status_code == 400 and api.state["settlements"] == 0


def test_the_tools_count_in_the_size_limit():
    tools = [{"type": "function", "function": {"name": "f", "description": "d" * 9000}}]
    almost = [{"role": "user", "content": "x" * (agent_llm.MAX_PROMPT_CHARS - 9000)}]
    with pytest.raises(ValueError, match="too long"):
        agent_llm.build_payload(almost, tools=tools)


def test_llm_answers_after_payment_with_the_fixed_model(api):
    sent = []

    async def complete(payload, http=None):
        sent.append(payload)
        return {"message": {"role": "assistant", "content": "hello"}, "finishReason": "stop", "usage": {}}

    api.monkeypatch.setattr(agent_llm, "complete", complete)
    response = post(api, "/api/v1/agent/llm/chat", {"messages": MESSAGES, "model": "expensive/model", "max_tokens": 99999}, PROOF)
    assert response.status_code == 200 and response.json()["message"]["content"] == "hello"
    assert sent[0]["model"] == agent_llm.MODEL and sent[0]["max_tokens"] == agent_llm.MAX_OUTPUT_TOKENS


def test_llm_failure_releases_the_payment(api):
    async def complete(payload, http=None):
        raise agent_llm.LLMUnavailable("upstream error 500")

    api.monkeypatch.setattr(agent_llm, "complete", complete)
    response = post(api, "/api/v1/agent/llm/chat", {"messages": MESSAGES}, PROOF)
    assert response.status_code == 502 and api.state["failed"]


# --- agent_llm ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("messages", [
    [], "hi", [{"role": "root", "content": "x"}], [{"role": "user", "content": ["image"]}], [{"role": "user"}],
    [{"role": "user", "content": "x"}] * (agent_llm.MAX_MESSAGES + 1),
])
def test_bad_messages_are_refused(messages):
    with pytest.raises(ValueError):
        agent_llm.build_payload(messages)


def test_only_known_fields_reach_the_model():
    payload = agent_llm.build_payload(
        [{"role": "user", "content": "hi", "evil": "x"}], tools=[{"type": "function", "function": {"name": "f"}}],
        max_tokens=10, temperature=9)
    assert payload["messages"] == [{"role": "user", "content": "hi"}]
    assert payload["temperature"] == 2.0 and payload["max_tokens"] == 10 and payload["tool_choice"] == "auto"
    with pytest.raises(ValueError):
        agent_llm.build_payload(MESSAGES, tools=[{"type": "function"}] * (agent_llm.MAX_TOOLS + 1))


def llm_client(status, body):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer sk-test"
        return httpx.Response(status, json=body)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_complete_returns_the_message_and_hides_the_reasoning(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    body = {"choices": [{"message": {"content": "hi", "reasoning": "secret thoughts"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
    answer = asyncio.run(agent_llm.complete(agent_llm.build_payload(MESSAGES), llm_client(200, body)))
    assert answer == {"message": {"role": "assistant", "content": "hi"}, "finishReason": "stop",
                      "usage": {"promptTokens": 5, "completionTokens": 2}}


@pytest.mark.parametrize("status,body", [(500, {}), (200, {"choices": []}),
                                         (200, {"choices": [{"message": {"content": "  "}}]})])
def test_complete_fails_when_nothing_useful_comes_back(monkeypatch, status, body):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    with pytest.raises(agent_llm.LLMUnavailable):
        asyncio.run(agent_llm.complete(agent_llm.build_payload(MESSAGES), llm_client(status, body)))
