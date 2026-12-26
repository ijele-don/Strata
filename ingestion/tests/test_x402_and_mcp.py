"""Tests for USDe/USDT0/YLDS adapters, x402 payment gate, and Strata MCP server."""

import base64
import json

import httpx
from fastapi.testclient import TestClient

from ingestion.src.adapters.stellar_issuers import (
    BridgedDollarAdapter,
    SyntheticDollarAdapter,
    YieldStablecoinAdapter,
)
from ingestion.src.api.server import create_app
from ingestion.src.api.x402 import X402Config
from ingestion.src.db.store import InMemoryStore
from mcp.strata_mcp import handle_rpc_request


def test_usde_usdt0_and_ylds_adapters() -> None:
    usde = SyntheticDollarAdapter().parse({
        "as_of": "2026-12-20",
        "perp_hedged_collateral_usd": 750_000_000,
        "exchange_custody_usd": 150_000_000,
        "liquid_stablecoin_usd": 100_000_000,
        "custodian_usd": {"Copper": 400_000_000},
        "bridge_exposure_bps": 10_000,
    })
    assert usde.asset_class == "SyntheticDollar"
    assert usde.bps_map["PerpHedgedCollateral"] == 7_500
    assert usde.bps_map["ExchangeCustody"] == 1_500
    assert usde.bridge_exposure_bps == 10_000

    usdt0 = BridgedDollarAdapter().parse({
        "as_of": "2026-12-20",
        "bridge_exposure_bps": 10_000,
        "holdings": [
            {"custodian": "Cantor Fitzgerald", "category": "TBillShort", "amount_usd": 800_000_000},
            {"custodian": "BDO Partner Bank", "category": "UninsuredBankCash", "amount_usd": 200_000_000},
        ],
    })
    assert usdt0.asset_class == "BridgedDollar"
    assert usdt0.bridge_exposure_bps == 10_000

    ylds = YieldStablecoinAdapter().parse({
        "as_of": "2026-12-20",
        "holdings": [
            {"custodian": "Figure", "category": "MMFGovt", "amount_usd": 65_000_000},
            {"custodian": "State Street", "category": "TBillShort", "amount_usd": 35_000_000},
        ],
    })
    assert ylds.asset_class == "Stablecoin"
    assert ylds.bps_map["MMFGovt"] == 6_500


def test_x402_payment_gate_and_agent_endpoints() -> None:
    store = InMemoryStore()
    cfg = X402Config(
        enabled=True,
        pay_to="GSTRATAPAYTO000000000000000000000000000000000000000000000",
        network="stellar:pubnet",
        amount_stroops=10_000,
    )
    app = create_app(store=store, x402_config=cfg)
    client = TestClient(app)
    client.post("/demo/seed")

    usdc_sac = "CCW67TSZV3SSS2HXMBQ5JFGCKJNXKZM7UQUWUZPUTHXSTZLEO7SJMI75"
    usde_sac = "CUSDEETHENASTELLARSYNTHETICDOLLAR000000000000000000000004"

    # Unpaid request -> 402 Payment Required with X-PAYMENT-REQUIRED header
    r_402 = client.get(f"/agent/risk-report/{usdc_sac}")
    assert r_402.status_code == 402
    assert "X-PAYMENT-REQUIRED" in r_402.headers

    # Valid X-PAYMENT receipt -> 200 OK
    receipt1 = base64.b64encode(json.dumps({
        "network": "stellar:pubnet",
        "payTo": cfg.pay_to,
        "amountStroops": 10_000,
        "txHash": "stellar_x402_tx_123",
    }).encode()).decode()

    r_ok = client.get(f"/agent/risk-report/{usdc_sac}", headers={"X-PAYMENT": receipt1})
    assert r_ok.status_code == 200
    assert r_ok.json()["riskAction"] == "Normal"

    # Replaying the exact same txHash -> 402 Payment Required
    r_replay = client.get(f"/agent/risk-report/{usdc_sac}", headers={"X-PAYMENT": receipt1})
    assert r_replay.status_code == 402

    # Fresh txHash succeeds on /agent/compare
    receipt2 = base64.b64encode(json.dumps({
        "network": "stellar:pubnet",
        "payTo": cfg.pay_to,
        "amountStroops": 10_000,
        "txHash": "stellar_x402_tx_456",
    }).encode()).decode()

    r_cmp = client.get(
        f"/agent/compare?assets={usdc_sac},{usde_sac}",
        headers={"X-PAYMENT": receipt2},
    )
    assert r_cmp.status_code == 200
    comparisons = r_cmp.json()["comparisons"]
    assert len(comparisons) == 2
    assert comparisons[1]["riskAction"] == "ThrottleBorrows"


def test_x402_horizon_on_chain_verification() -> None:
    pay_to = "GSTRATAPAYTO000000000000000000000000000000000000000000000"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/transactions/tx_good"):
            return httpx.Response(200, json={"successful": True})
        if url.endswith("/transactions/tx_good/operations"):
            return httpx.Response(200, json={
                "_embedded": {"records": [{"type": "payment", "to": pay_to, "amount": "0.0020000"}]}
            })
        if url.endswith("/transactions/tx_bad"):
            return httpx.Response(200, json={"successful": False})
        return httpx.Response(404)

    cfg = X402Config(
        enabled=True,
        pay_to=pay_to,
        network="stellar:pubnet",
        amount_stroops=10_000,
        horizon_url="https://horizon.example",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    store = InMemoryStore()
    client = TestClient(create_app(store=store, x402_config=cfg))
    client.post("/demo/seed")
    usdc_sac = "CCW67TSZV3SSS2HXMBQ5JFGCKJNXKZM7UQUWUZPUTHXSTZLEO7SJMI75"

    bad_hdr = base64.b64encode(json.dumps({
        "network": "stellar:pubnet", "payTo": pay_to, "amountStroops": 10_000, "txHash": "tx_bad",
    }).encode()).decode()
    assert client.get(f"/agent/risk-report/{usdc_sac}", headers={"X-PAYMENT": bad_hdr}).status_code == 402

    good_hdr = base64.b64encode(json.dumps({
        "network": "stellar:pubnet", "payTo": pay_to, "amountStroops": 10_000, "txHash": "tx_good",
    }).encode()).decode()
    assert client.get(f"/agent/risk-report/{usdc_sac}", headers={"X-PAYMENT": good_hdr}).status_code == 200


def test_mcp_server_tools_list_and_compare() -> None:
    store = InMemoryStore()
    client = TestClient(create_app(store=store))
    client.post("/demo/seed")

    r_list = handle_rpc_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, store)
    tool_names = [t["name"] for t in r_list["result"]["tools"]]
    assert "compare_stellar_assets" in tool_names

    usdc_sac = "CCW67TSZV3SSS2HXMBQ5JFGCKJNXKZM7UQUWUZPUTHXSTZLEO7SJMI75"
    r_call = handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "get_asset_risk_report", "arguments": {"asset_sac": usdc_sac}},
        },
        store,
    )
    payload = json.loads(r_call["result"]["content"][0]["text"])
    assert payload["currency"] == "USD"
    assert payload["collateralFactorBps"] > 9_500
