"""
Strata MCP Server (JSON-RPC 2.0 over stdio).

Allows AI agents (alongside Raven MCP / Stellar Skills) to query reserve
composition, custodian concentration, bridge exposure, and Blend v2.1
collateral risk signals across Stellar stablecoins, tokenized funds, and
regional anchors.

Usage:
  python -m mcp.strata_mcp
"""

from __future__ import annotations

import json
import sys
from typing import Any

from ingestion.src.canonicaliser.taxonomy import CANONICAL_CATEGORIES
from ingestion.src.db.store import SnapshotStore, compute_freshness_class, create_store

TIER_WEIGHTS = {0: 10_000, 1: 9_800, 2: 9_600, 3: 8_500}

TOOLS = [
    {
        "name": "list_covered_assets",
        "description": "List all Stellar stablecoins, tokenized funds, synthetic/bridged dollars, and regional anchors tracked by Strata.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_asset_risk_report",
        "description": "Get reserve tier breakdown, custodian concentration, bridge exposure, freshness, and Blend v2.1 collateral factor for an asset SAC.",
        "inputSchema": {
            "type": "object",
            "properties": {"asset_sac": {"type": "string"}},
            "required": ["asset_sac"],
        },
    },
    {
        "name": "compare_stellar_assets",
        "description": "Compare reserve liquidity, collateral factor, and concentration/bridge risk across multiple Stellar asset SACs.",
        "inputSchema": {
            "type": "object",
            "properties": {"asset_sacs": {"type": "array", "items": {"type": "string"}}},
            "required": ["asset_sacs"],
        },
    },
    {
        "name": "get_taxonomy",
        "description": "Return Strata Taxonomy v3 reserve categories and settlement tiers.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def build_risk_report(store: SnapshotStore, asset_sac: str) -> dict[str, Any]:
    assets = {a["assetSac"]: a for a in store.list_assets()}
    asset = assets.get(asset_sac)
    snap = store.get_latest_snapshot(asset_sac)
    if asset is None or snap is None:
        return {"assetSac": asset_sac, "error": "No published snapshot"}

    tier_bps = {0: 0, 1: 0, 2: 0, 3: 0}
    for c in snap.composition:
        t = int(c["tier"])
        tier_bps[t] = tier_bps.get(t, 0) + int(c["bps"])

    factor = sum(tier_bps[t] * TIER_WEIGHTS[t] for t in range(4)) // 10_000
    conc_breach = snap.max_single_custodian_bps > 2_500
    bridge_breach = snap.bridge_exposure_bps > 5_000
    freshness = asset["freshnessClass"]

    if freshness == "Lapsed":
        action = "FreezeNewBorrows"
        borrow_cap_bps = 0
        factor = max(0, factor - 500)
    elif conc_breach or bridge_breach:
        action = "ThrottleBorrows"
        borrow_cap_bps = 5_000
        if conc_breach:
            factor = max(0, factor - 300)
        if bridge_breach:
            factor = max(0, factor - 200)
    else:
        action = "Normal"
        borrow_cap_bps = 10_000

    return {
        "assetSac": asset_sac,
        "displayName": asset["displayName"],
        "currency": asset.get("currency", "USD"),
        "assetClass": asset.get("assetClass", "Stablecoin"),
        "freshnessClass": freshness,
        "isAttested": snap.is_attested,
        "collateralFactorBps": factor,
        "borrowCapMultiplierBps": borrow_cap_bps,
        "riskAction": action,
        "maxSingleCustodianBps": snap.max_single_custodian_bps,
        "bridgeExposureBps": snap.bridge_exposure_bps,
        "tierBps": tier_bps,
    }


def handle_rpc_request(req: dict[str, Any], store: SnapshotStore) -> dict[str, Any]:
    req_id = req.get("id")
    method = req.get("method")
    params = req.get("params") or {}

    if method == "initialize":
        result = {
            "protocolVersion": "2024-11-05",
            "serverInfo": {"name": "strata-mcp", "version": "0.3.0"},
            "capabilities": {"tools": {}},
        }
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "list_covered_assets":
            payload = {"assets": store.list_assets()}
        elif name == "get_asset_risk_report":
            payload = build_risk_report(store, str(args.get("asset_sac", "")))
        elif name == "compare_stellar_assets":
            sacs = [str(s) for s in args.get("asset_sacs", [])]
            payload = {"comparisons": [build_risk_report(store, s) for s in sacs]}
        elif name == "get_taxonomy":
            payload = {
                code: {"tier": info[0].value, "ordinal": info[1], "description": info[2]}
                for code, info in CANONICAL_CATEGORIES.items()
            }
        else:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            }
        result = {"content": [{"type": "text", "text": json.dumps(payload)}]}
    else:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Unknown method: {method}"},
        }

    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def main() -> None:
    store = create_store()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        resp = handle_rpc_request(req, store)
        sys.stdout.write(json.dumps(resp) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
