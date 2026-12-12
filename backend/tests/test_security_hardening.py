"""Credit purchases must be checked on the chain, and no endpoint may leak a secret or an internal error."""
import asyncio
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:5432/x")

import agent_payments as ap  # noqa: E402
import main  # noqa: E402
import payment_verification as pv  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

TREASURY = "0202e5a88e2baf0306484eced583f8642902752668b4b91070dc2abd01d6304d2cd8"
PAYER = "02" + "ab" * 33
OTHER = "01" + "cd" * 32
TX = "e" * 64


def deploy(target=TREASURY, amount=10_000_000_000, payer=PAYER):
    return {
        "header": {"account": payer},
        "session": {"Transfer": {"args": [["amount", {"parsed": str(amount)}], ["target", {"parsed": target}]]}},
    }


def chain(target=TREASURY, amount=10_000_000_000, payer=PAYER, error=None, executed=True):
    result = {"deploy": deploy(target, amount, payer)}
    if executed:
        result["execution_info"] = {"execution_result": {"Version2": {"error_message": error, "transfers": ["t"]}}}
    return result


def test_only_a_transfer_to_the_treasury_from_the_payer_counts():
    assert pv.check_treasury_transfer(deploy(), {TREASURY}, PAYER) == {"payer": PAYER, "amount_motes": 10_000_000_000}
    for bad, why in [
        (dict(deploy=deploy(target=OTHER)), "not a payment"),  # a transfer to your own second account
        (dict(deploy=deploy(), wallet=OTHER), "not made by this wallet"),
        (dict(deploy=deploy(amount=1), min_motes=2), "Insufficient"),
        (dict(deploy={"header": {"account": PAYER}, "session": {"ModuleBytes": {}}}), "not a payment"),
        (dict(deploy=None), "Could not read"),
    ]:
        with pytest.raises(ValueError, match=why):
            pv.check_treasury_transfer(bad["deploy"], {TREASURY}, bad.get("wallet", PAYER), bad.get("min_motes", 0))


@pytest.fixture
def ledger(monkeypatch):
    state = {"result": chain(), "credits": []}

    async def rpc(method, params):
        if state["result"] is None:
            raise ValueError("not found")
        return state["result"]

    async def credit(**kwargs):
        first = kwargs["tx_hash"] not in {c["tx_hash"] for c in state["credits"]}
        state["credits"].append(kwargs)
        return first

    monkeypatch.setattr(ap, "_rpc_call", rpc)
    monkeypatch.setattr(main, "process_payment_usd", credit)
    monkeypatch.setattr(main, "get_cspr_usd_rate", lambda: 0.002)
    main.limiter.reset()
    return state


def run(coro):
    return asyncio.run(coro)


def test_the_credit_is_the_on_chain_amount_not_what_the_caller_says(ledger):
    done = run(main._verified_credit(TX, PAYER))
    assert done["success"] and done["creditsUsd"] == 0.02 and done["credited"] is True  # 10 CSPR at $0.002
    assert ledger["credits"][0]["wallet_address"] == PAYER and ledger["credits"][0]["amount_usd"] == 0.02


def test_a_second_claim_of_the_same_deploy_credits_nothing(ledger):
    run(main._verified_credit(TX, PAYER))
    again = run(main._verified_credit(TX, PAYER))
    assert again["credited"] is False and "already" in again["message"]


@pytest.mark.parametrize("result,fragment", [
    (chain(target=OTHER), "treasury"),
    (chain(error="out of gas"), "failed on blockchain"),
    (chain(payer=OTHER), "not made by this wallet"),
    (chain(amount=1), "too small"),
    (None, "not found"),
])
def test_unverifiable_payments_credit_nothing(ledger, result, fragment):
    ledger["result"] = result
    with pytest.raises(HTTPException) as caught:
        run(main._verified_credit(TX, PAYER))
    assert fragment in caught.value.detail and ledger["credits"] == []


def test_an_unexecuted_deploy_is_pending_not_credited(ledger):
    ledger["result"] = chain(executed=False)
    assert run(main._verified_credit(TX, PAYER))["pending"] is True and ledger["credits"] == []


def test_the_recover_endpoints_ignore_the_amount_and_tokens_in_the_request(ledger):
    client = TestClient(main.app)
    response = client.post("/api/payment/recover", params={"deployHash": TX, "wallet": PAYER, "amount": 1e9, "tokens": 10**9})
    assert response.status_code == 200 and response.json()["creditsUsd"] == 0.02
    assert ledger["credits"][0]["amount_usd"] == 0.02

    ledger["credits"].clear()
    ledger["result"] = chain(target=OTHER)
    refused = client.post("/api/payment/recover", params={"deployHash": "f" * 64, "wallet": PAYER, "tokens": 10**9})
    assert refused.status_code == 400 and ledger["credits"] == []

    batch = client.post("/api/payment/recover-batch", params={"wallet": PAYER}, json=["f" * 64])
    assert batch.json()["summary"]["credited"] == 0 and batch.json()["summary"]["failed"] == 1


def test_payment_verify_and_legacy_verify_use_the_same_check(ledger):
    client = TestClient(main.app)
    ledger["result"] = chain(target=OTHER)
    assert client.post("/api/payment/verify", json={"wallet": PAYER, "deployHash": TX, "amount": 10, "tokens": 100}).status_code == 400
    assert client.post("/api/payments/verify", json={"walletAddress": PAYER, "txHash": TX}).status_code == 400
    assert ledger["credits"] == []


# --- x402 credit purchases (the deploy is submitted by us, then checked) ---------------------------------------
@pytest.fixture
def node(monkeypatch, ledger):
    """A fake Casper node: accepts any deploy, then reports ``ledger['result']``"""
    import base64
    import json

    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        method = json.loads(request.content)["method"]
        if method == "account_put_deploy":
            return httpx.Response(200, json={"result": {"deploy_hash": TX}})
        return httpx.Response(200, json={"result": ledger["result"]})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: real(transport=httpx.MockTransport(handler)))

    def header(chain_name):
        proof = {"deployJson": {"deploy": {"header": {"chain_name": chain_name}, "hash": TX}}, "wallet": PAYER}
        return {"PAYMENT-SIGNATURE": base64.b64encode(json.dumps(proof).encode()).decode()}

    return header


def test_mainnet_credit_pack_needs_a_real_payment_to_the_treasury(node, ledger):
    client = TestClient(main.app)
    ledger["result"] = chain(target=OTHER, amount=2_500_000_000)  # 2.5 CSPR to my other account
    refused = client.post("/api/v1/agent/buy-credits?pack=starter", headers=node("casper"))
    assert refused.status_code == 400 and ledger["credits"] == []

    ledger["result"] = chain(amount=1_100_000_000_000)  # the pack price (2.20 USD at 0.002) to the treasury
    paid = client.post("/api/v1/agent/buy-credits?pack=starter", headers=node("casper"))
    assert paid.status_code == 200 and ledger["credits"][0]["amount_usd"] == 2.2


def test_testnet_x402_credit_needs_a_real_payment_to_the_treasury(node, ledger, monkeypatch):
    import db
    credited = []

    async def manual(*args):
        credited.append(args)

    monkeypatch.setattr(db, "process_payment_manual", manual)
    client = TestClient(main.app)
    ledger["result"] = chain(target=OTHER, amount=2_500_000_000)
    refused = client.post("/api/buy-credits-x402", headers=node("casper-test"))
    assert refused.status_code == 400 and credited == []
    # anyone's successful testnet deploy used to be enough through the verify endpoint
    assert client.get("/api/buy-credits-x402/verify", params={"deployHash": TX, "wallet": OTHER}).status_code == 400

    ledger["result"] = chain(amount=int(main.X402_AMOUNT_MOTES))
    assert client.post("/api/buy-credits-x402", headers=node("casper-test")).status_code == 200 and len(credited) == 1


# --- leaks ---------------------------------------------------------------------------------------------------
def test_a_500_never_returns_the_underlying_error(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:hunter2hunter2@db.example/prod")

    async def leaky():
        raise HTTPException(status_code=500, detail="could not connect to postgresql://user:hunter2hunter2@db.example/prod")

    async def crash():
        raise RuntimeError("boom with hunter2hunter2")

    main.app.add_api_route("/__test/leaky", leaky)
    main.app.add_api_route("/__test/crash", crash)
    client = TestClient(main.app, raise_server_exceptions=False)
    for path in ("/__test/leaky", "/__test/crash"):
        response = client.get(path)
        assert response.status_code == 500 and "hunter2" not in response.text and "postgresql" not in response.text
    assert client.get("/__test/missing").status_code == 404  # other statuses keep their own answer


def test_the_secret_redaction_covers_the_known_secrets(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123456:ABCDEF-secret-token")
    assert "secret-token" not in main._redact_secrets("failed for https://api.telegram.org/bot123456:ABCDEF-secret-token/sendMessage")


def test_the_verification_webhook_refuses_an_empty_or_missing_secret(monkeypatch):
    client = TestClient(main.app)
    body = {"username": "djaf", "code": "123456", "wallet": PAYER}
    monkeypatch.delenv("WEBHOOK_SECRET", raising=False)
    assert client.post("/webhook/verification", json={**body, "secret": ""}).status_code == 403
    assert client.post("/webhook/verification", json=body).status_code == 403
    monkeypatch.setenv("WEBHOOK_SECRET", "s3cret-value")
    assert client.post("/webhook/verification", json={**body, "secret": "wrong"}).status_code == 403
