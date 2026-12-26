"""Tests for live HTTP & stellar.toml reserve fetchers and POST /ingest/live."""

import json
import httpx
import pytest
from fastapi.testclient import TestClient

from ingestion.src.adapters.live_fetchers import LiveIssuerFetcher, StellarTomlFetcher
from ingestion.src.api.server import create_app
from ingestion.src.db.store import InMemoryStore


SAMPLE_TOML = """
VERSION="2.0.0"

[[CURRENCIES]]
code="BRLA"
issuer="GBRTEST"
reserve_disclosure_url="https://brla.example/reserves.json"
"""


def _mock_client() -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://brla.example/.well-known/stellar.toml":
            return httpx.Response(200, text=SAMPLE_TOML)
        if url == "https://brla.example/reserves.json":
            return httpx.Response(200, json={
                "issuer_id": "brla-digital",
                "as_of": "2026-12-20",
                "holdings": [
                    {"custodian": "Banco BTG", "category": "SovereignBillShort", "amount_usd": 7_000_000},
                    {"custodian": "Banco Inter", "category": "InsuredBankCash", "amount_usd": 3_000_000},
                ],
            })
        if url == "https://paxos.example/pyusd.json":
            return httpx.Response(200, json={
                "issuer_id": "paxos",
                "as_of": "2026-12-20",
                "us_treasury_repos_usd": 600_000_000,
                "us_treasury_bills_usd": 350_000_000,
                "insured_bank_cash_usd": 50_000_000,
                "custodian_cash_usd": {"State Street": 50_000_000},
            })
        return httpx.Response(404, text="not found")

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_stellar_toml_discovery_and_pyusd_live_fetch() -> None:
    client = _mock_client()
    toml_fetcher = StellarTomlFetcher(client=client)
    anchor_report = await toml_fetcher.fetch_anchor_report("brla.example", "BRLA")
    assert anchor_report.currency == "BRLA"
    assert anchor_report.asset_class == "RegionalAnchor"
    assert anchor_report.bps_map["SovereignBillShort"] == 7_000

    live = LiveIssuerFetcher(client=client)
    pyusd_report = await live.fetch("pyusd", url="https://paxos.example/pyusd.json")
    assert pyusd_report.issuer_id == "paxos"
    assert pyusd_report.bps_map["ReposOvernight"] == 6_000
    assert pyusd_report.max_single_custodian_bps == 500


def test_post_ingest_live_endpoint() -> None:
    live = LiveIssuerFetcher(client=_mock_client())
    app = create_app(store=InMemoryStore(), live_fetcher=live)
    client = TestClient(app)

    r = client.post("/ingest/live", json={
        "source": "stellar_toml",
        "asset_sac": "CBRLA_SAC",
        "home_domain": "brla.example",
        "currency": "BRLA",
    })
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "stellar_toml"
    assert body["asset_class"] == "RegionalAnchor"
    assert body["snapshot"]["currency"] == "BRLA"
