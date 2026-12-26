# Ingestion API, x402 Payments & Strata MCP Guide

## 1. Ingestion HTTP API (`ingestion/src/api/server.py`)

| Method & Path | Description |
|---|---|
| `GET /health` | Service health check |
| `GET /categories` | Return Taxonomy v3 (17 categories, tiers, ordinals, descriptions) |
| `POST /assets` | Register a Stellar asset (`asset_sac`, `issuer_id`, `display_name`, `currency`, `asset_class`, `covenant_class`) |
| `GET /assets` | List covered assets with `as_of`-based `freshnessClass` and `isAttested` |
| `POST /ingest/genius` | Fetch `/.well-known/strata-composition.json`, canonicalise, and queue snapshot |
| `POST /ingest/stellar-issuer` | Normalise `circle`, `pyusd`, `synthetic_dollar`, `bridged_dollar`, `yield_stablecoin`, `tokenized_fund`, or `stellar_anchor` payload |
| `POST /ingest/live` | Fetch live JSON or `stellar.toml` reserve disclosure (`source`, `url` or `home_domain` + `currency`) |
| `POST /ingest/pdf` | Extract PDF table rows via `pdfplumber` + ML classifier; pass `auto_queue=true` to save a pending snapshot when all rows pass confidence |
| `GET /snapshots/pending` | Poll pending snapshots for the TypeScript relay |
| `PATCH /snapshots/{id}/published` | Mark snapshot published with `{ cid, reportHash, txHash }` |
| `GET /snapshots/{asset_sac}/latest` | Latest published snapshot (Web UI shape) |
| `GET /snapshots/{asset_sac}/history` | Snapshot history (up to 24) |
| `GET /review-queue` | List low-confidence PDF classifications (`pending_only=true|false`) |
| `PATCH /review-queue/{item_id}` | Resolve a review item with `{ "category_code": "..." }` |
| `POST /demo/seed` | Idempotently seed 9 realistic Stellar assets (USDC, EURC, PYUSD, USDe, USDT0, YLDS, BENJI, JQQQ, BRLA) |
| `GET /agent/risk-report/{asset_sac}` | **x402-gated** single-asset risk report |
| `GET /agent/compare?assets=SAC1,SAC2` | **x402-gated** multi-asset comparison |

---

## 2. `x402` Stellar Micro-Payments (`ingestion/src/api/x402.py`)

When `STRATA_X402_PAY_TO` is set, `/agent/*` endpoints enforce HTTP `402 Payment Required`:

1. **Unpaid request** returns status `402` with `X-PAYMENT-REQUIRED` (base64-encoded JSON challenge):
   ```json
   {
     "x402Version": 1,
     "accepts": [{
       "scheme": "exact",
       "network": "stellar:pubnet",
       "maxAmountRequired": "10000",
       "resource": "/agent/compare",
       "payTo": "G...",
       "asset": "USDC:GA5ZSEJYB37JRC5AVCIA5MOP4RHTM335X2KGX3IHOJAPP5RE34K4KZVN"
     }]
   }
   ```
2. **Paid retry** sends `X-PAYMENT: <base64(json)>`:
   ```json
   {
     "network": "stellar:pubnet",
     "payTo": "G...",
     "amountStroops": 10000,
     "txHash": "stellar_tx_hash..."
   }
   ```
3. **Verification & Replay Protection:**
   - If `STRATA_X402_HORIZON_URL` is set, the server queries Horizon `/transactions/{txHash}` and `/operations` to verify the transaction succeeded and paid `>= amountStroops` to `payTo`.
   - Every `txHash` is recorded in a thread-safe replay guard; reusing a `txHash` returns `402`.

---

## 3. Strata MCP Server (`mcp/strata_mcp.py`)

Run over stdio (JSON-RPC 2.0) for AI treasury agents and IDE/CLI clients:

```bash
PYTHONPATH=. python -m mcp.strata_mcp
```

### Exposed MCP Tools
- `list_covered_assets` — list all tracked assets, currencies, asset classes, and freshness states.
- `get_asset_risk_report` (`asset_sac`) — return tier breakdown, `collateralFactorBps`, `borrowCapMultiplierBps`, `riskAction`, `maxSingleCustodianBps`, and `bridgeExposureBps`.
- `compare_stellar_assets` (`asset_sacs: string[]`) — side-by-side comparison across multiple assets.
- `get_taxonomy` — return all 17 Taxonomy v3 categories and tiers.

---

## 4. Live Poller & `stellar.toml` Discovery (`ingestion/src/poller.py`)

`StellarTomlFetcher` reads `https://<home_domain>/.well-known/stellar.toml`, locates the matching `[[CURRENCIES]]` entry, and fetches `reserve_disclosure_url` (or `attestation_of_reserve`).

Example `sources.json` for `python -m ingestion.src.poller --config sources.json --api http://localhost:8000`:

```json
[
  {
    "source": "circle",
    "asset_sac": "CCW67TSZV3SSS2HXMBQ5JFGCKJNXKZM7UQUWUZPUTHXSTZLEO7SJMI75",
    "url": "https://issuer.example/circle-usdc.json"
  },
  {
    "source": "stellar_toml",
    "asset_sac": "CBRLANCHOR...",
    "home_domain": "brla.digital",
    "currency": "BRLA"
  }
]
```
