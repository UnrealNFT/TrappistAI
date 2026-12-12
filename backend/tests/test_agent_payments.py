import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import os  # noqa: E402

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:5432/x")
import agent_payments as ap  # noqa: E402

SCHEMA = """
CREATE TABLE agent_payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    deploy_hash VARCHAR(128) UNIQUE NOT NULL,
    wallet_address VARCHAR(128) NOT NULL,
    amount_cspr NUMERIC NOT NULL,
    amount_motes BIGINT NOT NULL,
    resource VARCHAR(32) NOT NULL,
    cost_usd NUMERIC NOT NULL,
    generated_url TEXT,
    status VARCHAR(32) NOT NULL DEFAULT 'settled',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text(SCHEMA))

    @contextmanager
    def session():
        conn = engine.connect()
        try:
            yield conn
        finally:
            conn.close()

    monkeypatch.setattr(ap, "get_db_session", session)
    return engine


def claim(tx="a" * 64):
    return ap.claim_agent_payment(tx, "02" + "ab" * 33, 170.0, 170_000_000_000, "token", 0.25)


def test_a_payment_can_only_be_claimed_once(db):
    assert claim() is True
    assert claim() is False


def test_a_failed_payment_can_be_claimed_again(db):
    assert claim() is True
    assert ap.mark_agent_payment_failed("a" * 64, "build failed") is True
    assert claim() is True
    assert claim() is False


def test_different_hashes_are_independent(db):
    assert claim("a" * 64) is True
    assert claim("b" * 64) is True


# ---------------------------------------------------------------------------
# settle_agent_payment: the payer must be the expected wallet
# ---------------------------------------------------------------------------
import asyncio  # noqa: E402

PAYER = "02" + "ab" * 33


def chain_deploy(account=PAYER):
    return {
        "deploy": {
            "header": {"account": account},
            "session": {"Transfer": {"args": [
                ["amount", {"parsed": "200000000000"}],
                ["target", {"parsed": ap.TREASURY_WALLET}],
            ]}},
        },
        "execution_info": {"execution_result": {"Version2": {"error_message": None}}},
    }


@pytest.fixture
def settle(monkeypatch):
    async def rpc(method, params):
        return {"deploy": chain_deploy(rpc.account)["deploy"], "execution_info": chain_deploy()["execution_info"]}

    rpc.account = PAYER
    monkeypatch.setattr(ap, "_rpc_call", rpc)
    monkeypatch.setattr(ap, "_is_payment_used", lambda tx: False)
    monkeypatch.setattr(ap, "get_price_cspr", lambda resource, price_usd=None: 170.0)

    def run(**kwargs):
        return asyncio.run(ap.settle_agent_payment(
            {"deploy": {"hash": "d" * 64, "header": {"chain_name": ap.AGENT_CHAIN_NAME}}}, PAYER, "token", **kwargs))

    run.rpc = rpc
    return run


def test_settle_returns_the_payer(settle):
    assert settle(expected_payer=PAYER)["payer"] == PAYER


def test_settle_refuses_a_payment_made_by_someone_else(settle):
    settle.rpc.account = "01" + "cd" * 32
    with pytest.raises(ValueError, match="not made by the wallet"):
        settle(expected_payer=PAYER)


def test_settle_without_expected_payer_keeps_the_old_behaviour(settle):
    settle.rpc.account = "01" + "cd" * 32
    assert settle()["payer"] == "01" + "cd" * 32
