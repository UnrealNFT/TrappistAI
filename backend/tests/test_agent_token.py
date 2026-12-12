import asyncio
import base64
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:5432/x")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import agent_token as at  # noqa: E402

PUBKEY = "01" + "ab" * 32
TX = "c" * 64


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.state.limiter = at.limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.include_router(at.router)
    at.limiter.reset()

    async def mint_fee(network):
        return 300 * at.MOTES_PER_CSPR

    async def balance(network, pk):
        return 1500 * at.MOTES_PER_CSPR

    async def exists(network, name, symbol):
        return False

    async def download(url):
        return b"png-bytes"

    async def upload(network, data):
        return "https://ipfs.example/logo"

    async def build(network, payload):
        build.payload = payload
        return {"transaction": {"Version1": {}}, "txHash": TX, "paymentFee": str(300 * at.MOTES_PER_CSPR)}

    monkeypatch.setattr(at, "_mint_fee_motes", mint_fee)
    monkeypatch.setattr(at, "_balance_motes", balance)
    monkeypatch.setattr(at, "_name_or_symbol_exists", exists)
    monkeypatch.setattr(at, "_download_logo", download)
    monkeypatch.setattr(at, "_upload_icon", upload)
    monkeypatch.setattr(at, "_build_transaction", build)
    client = TestClient(app)
    client.build = build
    return client


def body(**overrides):
    base = {
        "network": "testnet",
        "sender": PUBKEY,
        "name": "Football Coin",
        "symbol": "goal",
        "description": "The token of football fans",
        "logoUrl": "https://example.com/logo.png",
        "initialBuy": "1000",
    }
    base.update(overrides)
    return base


def test_create_token_returns_unsigned_transaction_and_cost(client):
    r = client.post("/api/v1/agent/create-token", json=body())
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["txHash"] == TX and data["chainName"] == "casper-test"
    assert data["costCspr"] == {"initialBuy": "1000", "mintFee": "300", "total": "1300"}
    assert data["warnings"] == [] and data["iconUri"] == "https://ipfs.example/logo"
    sent = client.build.payload
    assert sent["symbol"] == "GOAL" and sent["initialCreatorPurchase"] == str(1000 * at.MOTES_PER_CSPR)
    assert sent["graduationThreshold"] == str(100000 * at.MOTES_PER_CSPR) and sent["marketType"] == "bonding"


@pytest.mark.parametrize(
    "override, message",
    [
        ({"initialBuy": "999"}, "at least 1,000"),
        ({"initialBuy": "5000", "graduationThreshold": "5000"}, "strictly below"),
        ({"graduationThreshold": "4999"}, "at least 5,000"),
        ({"symbol": "AB"}, "symbol"),
        ({"symbol": "TOOLONGSYM"}, "symbol"),
        ({"name": "ab"}, "name"),
        ({"description": "short"}, "description"),
        ({"sender": "03" + "ab" * 32}, "public key"),
        ({"initialBuy": "1000.0000000001"}, "9 decimals"),
        ({"projectUri": "ftp://x.com"}, "projectUri"),
        ({"iconUri": "https://ipfs.example/x"}, "exactly one"),
        ({"logoUrl": None}, "exactly one"),
    ],
)
def test_invalid_requests_are_refused(client, override, message):
    r = client.post("/api/v1/agent/create-token", json=body(**override))
    assert r.status_code == 400 and message in r.json()["detail"]


def test_insufficient_balance_is_refused_before_uploading_the_logo(client, monkeypatch):
    async def balance(network, pk):
        return 1000 * at.MOTES_PER_CSPR

    async def upload(network, data):
        raise AssertionError("the logo must not be uploaded for an unfunded wallet")

    monkeypatch.setattr(at, "_balance_motes", balance)
    monkeypatch.setattr(at, "_upload_icon", upload)
    r = client.post("/api/v1/agent/create-token", json=body())
    assert r.status_code == 400 and "insufficient balance" in r.json()["detail"]


def test_unknown_balance_and_existing_name_only_warn(client, monkeypatch):
    async def balance(network, pk):
        return None

    async def exists(network, name, symbol):
        return True

    monkeypatch.setattr(at, "_balance_motes", balance)
    monkeypatch.setattr(at, "_name_or_symbol_exists", exists)
    r = client.post("/api/v1/agent/create-token", json=body())
    assert r.status_code == 200 and len(r.json()["warnings"]) == 2 and r.json()["balanceCspr"] is None


def test_icon_uri_skips_download_and_upload(client, monkeypatch):
    async def fail(*args):
        raise AssertionError("not expected")

    monkeypatch.setattr(at, "_download_logo", fail)
    monkeypatch.setattr(at, "_upload_icon", fail)
    r = client.post("/api/v1/agent/create-token", json=body(logoUrl=None, iconUri="https://ipfs.example/x"))
    assert r.status_code == 200 and r.json()["iconUri"] == "https://ipfs.example/x"


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/a.png",
        "file:///etc/passwd",
        "https://localhost/a.png",
        "https://127.0.0.1/a.png",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/a.png",
        "https://[::1]/a.png",
    ],
)
def test_logo_download_refuses_non_public_targets(url):
    with pytest.raises(at.HTTPException) as exc:
        asyncio.run(at._download_logo(url))
    assert exc.value.status_code == 400


def test_create_token_is_rate_limited(client):
    codes = [client.post("/api/v1/agent/create-token", json=body(symbol="X")).status_code for _ in range(11)]
    assert codes[-1] == 429


def test_status_pending_failed_and_succeeded(client, monkeypatch):
    states = iter([("pending", None, None), ("failed", "Out of gas", None), ("succeeded", None, PUBKEY)])

    async def state(network, tx):
        return next(states)

    class Resp:
        status_code = 200

        def json(self):
            owner = at._account_hash(PUBKEY)
            return {"data": [
                {"symbol": "OTHER", "owner_address": owner},
                {"symbol": "GOAL", "owner_address": owner, "name": "Football Coin",
                 "token_address": "tok", "contract_hash": "ch", "market_cap": "2000000000"},
            ]}

    async def get(network, path, params=None):
        return Resp()

    monkeypatch.setattr(at, "_execution_state", state)
    monkeypatch.setattr(at, "_ghostminter_get", get)
    url = f"/api/v1/agent/create-token/status/{TX}?network=testnet&symbol=goal"
    assert client.get(url).json()["state"] == "pending"
    failed = client.get(url).json()
    assert failed["state"] == "failed" and failed["error"] == "Out of gas"
    done = client.get(url).json()
    assert done["state"] == "succeeded" and done["indexed"] is True and done["tokenAddress"] == "tok"
    assert done["ghostminterUrl"].endswith("/tokens/tok")


def test_status_rejects_malformed_hash(client):
    assert client.get("/api/v1/agent/create-token/status/nothex").status_code == 400


# ---------------------------------------------------------------------------
# Mainnet: the service is paid with x402
# ---------------------------------------------------------------------------
def proof(wallet=PUBKEY):
    payload = {"deployJson": {"deploy": {"hash": "d" * 64}}, "wallet": wallet}
    return base64.b64encode(json.dumps(payload).encode()).decode()


@pytest.fixture
def paid(client, monkeypatch):
    """Mainnet with the payment layer replaced by recorders"""
    calls = {"claim": 0, "failed": [], "recorded": 0, "settle_kwargs": None}

    async def fee():
        return at.Decimal("170")

    async def settle(deploy_json, wallet, resource, price_usd=None, expected_payer=None):
        calls["settle_kwargs"] = {"wallet": wallet, "resource": resource, "expected_payer": expected_payer}
        return {"deploy_hash": "d" * 64, "wallet": wallet, "amount_cspr": 170.0,
                "amount_motes": 170_000_000_000, "cost_usd": 0.25, "payer": wallet}

    def claim(*args):
        calls["claim"] += 1
        return calls.get("claim_result", True)

    monkeypatch.setattr(at, "_service_fee_cspr", fee)
    monkeypatch.setattr(at, "create_agent_challenge", lambda resource, url, desc: "CHALLENGE")
    monkeypatch.setattr(at, "settle_agent_payment", settle)
    monkeypatch.setattr(at, "claim_agent_payment", claim)
    monkeypatch.setattr(at, "mark_agent_payment_failed", lambda tx, reason="": calls["failed"].append((tx, reason)))
    monkeypatch.setattr(at, "_record_agent_payment", lambda *a: calls.__setitem__("recorded", calls["recorded"] + 1))
    client.calls = calls
    return client


def test_testnet_stays_free(paid):
    r = paid.post("/api/v1/agent/create-token", json=body())
    assert r.status_code == 200 and "serviceFee" not in r.json() and paid.calls["claim"] == 0


def test_mainnet_without_proof_gets_a_402_challenge(paid):
    r = paid.post("/api/v1/agent/create-token", json=body(network="mainnet"))
    assert r.status_code == 402
    assert r.headers["PAYMENT-REQUIRED"] == "CHALLENGE" and r.json()["costCspr"] == 170.0
    assert paid.build.__dict__.get("payload") is None  # nothing was built or uploaded


def test_invalid_request_is_refused_before_the_402(paid):
    r = paid.post("/api/v1/agent/create-token", json=body(network="mainnet", initialBuy="10"))
    assert r.status_code == 400


def test_unfunded_wallet_is_refused_before_the_402_and_counts_the_fee(paid, monkeypatch):
    async def balance(network, pk):
        return 1400 * at.MOTES_PER_CSPR  # covers 1,300 but not 1,300 + 170 + gas

    monkeypatch.setattr(at, "_balance_motes", balance)
    r = paid.post("/api/v1/agent/create-token", json=body(network="mainnet"))
    assert r.status_code == 400 and "service fee" in r.json()["detail"]


def test_mainnet_with_a_valid_proof_returns_the_transaction(paid):
    r = paid.post("/api/v1/agent/create-token", json=body(network="mainnet"), headers={"PAYMENT-SIGNATURE": proof()})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["chainName"] == "casper" and data["serviceFee"]["paymentTx"] == "d" * 64
    assert paid.calls["claim"] == 1 and paid.calls["recorded"] == 1 and paid.calls["failed"] == []
    assert paid.calls["settle_kwargs"] == {"wallet": PUBKEY.lower(), "resource": "token", "expected_payer": PUBKEY}


def test_proof_from_another_wallet_is_refused(paid):
    r = paid.post("/api/v1/agent/create-token", json=body(network="mainnet"),
                  headers={"PAYMENT-SIGNATURE": proof("01" + "cd" * 32)})
    assert r.status_code == 400 and "sender" in r.json()["detail"]
    assert paid.calls["claim"] == 0


def test_garbage_proof_is_refused(paid):
    r = paid.post("/api/v1/agent/create-token", json=body(network="mainnet"), headers={"PAYMENT-SIGNATURE": "%%%"})
    assert r.status_code == 400


def test_a_payment_already_claimed_is_refused(paid):
    paid.calls["claim_result"] = False
    r = paid.post("/api/v1/agent/create-token", json=body(network="mainnet"), headers={"PAYMENT-SIGNATURE": proof()})
    assert r.status_code == 400 and "already used" in r.json()["detail"]
    assert paid.calls["recorded"] == 0


def test_failure_after_payment_releases_the_payment_for_a_retry(paid, monkeypatch):
    async def broken_upload(network, data):
        raise at.HTTPException(status_code=502, detail="Ghostminter is unreachable")

    monkeypatch.setattr(at, "_upload_icon", broken_upload)
    r = paid.post("/api/v1/agent/create-token", json=body(network="mainnet"), headers={"PAYMENT-SIGNATURE": proof()})
    assert r.status_code == 502
    assert [tx for tx, _ in paid.calls["failed"]] == ["d" * 64] and paid.calls["recorded"] == 0


def test_fee_can_be_turned_off(paid, monkeypatch):
    monkeypatch.setitem(at.AGENT_PRICING_USD, "token", 0)
    r = paid.post("/api/v1/agent/create-token", json=body(network="mainnet"))
    assert r.status_code == 200 and "serviceFee" not in r.json()


# ---------------------------------------------------------------------------
# callbackUrl
# ---------------------------------------------------------------------------
PUBLIC_IP = "93.184.216.34"


@pytest.fixture
def callbacks(client, monkeypatch):
    started = []

    async def resolve(host):
        return None if host in ("localhost", "internal.example") else PUBLIC_IP

    monkeypatch.setattr(at, "_resolve_public_ip", resolve)
    monkeypatch.setattr(at, "_start_callback", lambda *args: started.append(args))
    client.started = started
    return client


def test_callback_is_registered_and_announced(callbacks):
    r = callbacks.post("/api/v1/agent/create-token", json=body(callbackUrl="https://agent.example/hook"))
    assert r.status_code == 200, r.text
    assert r.json()["callback"]["url"] == "https://agent.example/hook"
    assert callbacks.started == [("testnet", TX, "GOAL", "https://agent.example/hook")]


def test_no_callback_by_default(callbacks):
    r = callbacks.post("/api/v1/agent/create-token", json=body())
    assert "callback" not in r.json() and callbacks.started == []


@pytest.mark.parametrize(
    "url",
    [
        "http://agent.example/hook",
        "https://user:pass@agent.example/hook",
        "https://agent.example:8443/hook",
        "https://localhost/hook",
        "https://internal.example/hook",
        "ftp://agent.example/hook",
        "https://agent.example/" + "a" * 600,
    ],
)
def test_invalid_callback_urls_are_refused(callbacks, url):
    r = callbacks.post("/api/v1/agent/create-token", json=body(callbackUrl=url))
    assert r.status_code == 400 and "callbackUrl" in r.json()["detail"]
    assert callbacks.started == []


def test_invalid_callback_is_refused_before_the_402(paid, monkeypatch):
    r = paid.post("/api/v1/agent/create-token", json=body(network="mainnet", callbackUrl="http://agent.example/hook"))
    assert r.status_code == 400


def test_too_many_pending_callbacks(callbacks, monkeypatch):
    monkeypatch.setattr(at, "_pending_callbacks", set(range(at.MAX_PENDING_CALLBACKS)))
    r = callbacks.post("/api/v1/agent/create-token", json=body(callbackUrl="https://agent.example/hook"))
    assert r.status_code == 503


@pytest.fixture
def fast(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(at.asyncio, "sleep", no_sleep)


def watch(monkeypatch, statuses, **kwargs):
    delivered = []
    queue = iter(statuses)

    async def status(network, tx, symbol):
        item = next(queue)
        if isinstance(item, Exception):
            raise item
        return item

    async def deliver(url, payload):
        delivered.append((url, payload))

    monkeypatch.setattr(at, "_token_status", status)
    monkeypatch.setattr(at, "_deliver_callback", deliver)
    asyncio.run(at._watch_and_notify("testnet", TX, "GOAL", "https://agent.example/hook", **kwargs))
    return delivered


def test_watcher_waits_for_the_indexed_token(fast, monkeypatch):
    done = {"state": "succeeded", "indexed": True, "ghostminterUrl": "https://g/tokens/x"}
    delivered = watch(monkeypatch, [
        {"state": "pending"}, RuntimeError("node down"), {"state": "succeeded", "indexed": False}, done,
    ])
    assert delivered == [("https://agent.example/hook", done)]


def test_watcher_reports_a_failure(fast, monkeypatch):
    delivered = watch(monkeypatch, [{"state": "pending"}, {"state": "failed", "error": "Out of gas"}])
    assert delivered[0][1]["state"] == "failed"


def test_watcher_reports_expiry(fast, monkeypatch):
    monkeypatch.setattr(at, "CALLBACK_MAX_WAIT_SECONDS", -1)
    delivered = watch(monkeypatch, [])
    assert delivered[0][1]["state"] == "expired" and delivered[0][1]["txHash"] == TX


def test_delivery_is_retried(fast, monkeypatch):
    attempts = []

    async def post(url, payload):
        attempts.append(url)
        return len(attempts) == 3

    monkeypatch.setattr(at, "_post_callback", post)
    asyncio.run(at._deliver_callback("https://agent.example/hook", {"txHash": TX}))
    assert len(attempts) == 3


def test_post_is_pinned_to_the_checked_address(monkeypatch):
    seen = {}

    class FakeClient:
        def __init__(self, **kwargs):
            seen["follow_redirects"] = kwargs.get("follow_redirects")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json=None, headers=None, extensions=None):
            seen.update(url=url, headers=headers, extensions=extensions, json=json)
            return type("R", (), {"status_code": 204})()

    async def resolve(host):
        return PUBLIC_IP

    monkeypatch.setattr(at, "_resolve_public_ip", resolve)
    monkeypatch.setattr(at.httpx, "AsyncClient", FakeClient)
    assert asyncio.run(at._post_callback("https://agent.example/hook?a=1", {"x": 1})) is True
    assert seen["url"] == f"https://{PUBLIC_IP}/hook?a=1"
    assert seen["headers"] == {"Host": "agent.example"} and seen["extensions"] == {"sni_hostname": "agent.example"}
    assert seen["follow_redirects"] is False


def test_post_is_refused_if_the_host_became_private(monkeypatch):
    async def resolve(host):
        return None

    monkeypatch.setattr(at, "_resolve_public_ip", resolve)
    assert asyncio.run(at._post_callback("https://agent.example/hook", {})) is False
